"""Strict classic-ZIP manifest reader; independent of Flask or project persistence."""

import io
import stat
import struct
import zlib
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import (
    DESCRIPTION_FILE,
    README_FILE,
    VERSION_FILE,
    PackageMetadata,
    PackagePlan,
    PayloadEntry,
    TargetProfile,
)
from ovgme_builder.domain.paths import PackageError, PathIndex
from ovgme_builder.infrastructure.filesystem import copy_exact, safe_stat

SUPPORTED_COMPRESSION = frozenset({ZIP_STORED, ZIP_DEFLATED})
_EOCD = struct.Struct("<4s4H2LH")
_CENTRAL = struct.Struct("<4s6H3L5H2L")


def archive_stem(path: Path) -> str:
    if path.suffix.casefold() != ".zip":
        raise PackageError("An OvGME archive must have a .zip extension")
    return path.stem


def _central_count(source: BinaryIO, size: int, limits: ArchiveLimits) -> int:
    """Bound the central directory before ZipFile eagerly reads it into memory."""
    tail_size = min(size, _EOCD.size + 65_535)
    source.seek(size - tail_size)
    tail = source.read(tail_size)
    start = tail.rfind(b"PK\x05\x06")
    if start < 0 or len(tail) - start < _EOCD.size:
        raise PackageError("Invalid or truncated ZIP end record")
    _, disk, cd_disk, disk_count, count, cd_size, cd_offset, comment = _EOCD.unpack_from(
        tail, start
    )
    if disk or cd_disk or disk_count != count:
        raise PackageError("Multi-disk ZIP archives are not supported")
    if count == 65_535 or cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        raise PackageError("ZIP64 is not supported until verified against the client")
    if len(tail) - start != _EOCD.size + comment:
        raise PackageError("Invalid ZIP end record or trailing content")
    if cd_offset + cd_size != size - tail_size + start:
        raise PackageError("Unsupported ZIP layout (ZIP64, prepended or extra data)")
    limits.check_count(count)
    limits.check_central(cd_size)
    _validate_central_records(source, int(cd_offset), int(cd_size), int(count))
    return int(count)


def _validate_central_records(source: BinaryIO, offset: int, size: int, count: int) -> None:
    """Check declared record count before ZipFile allocates ZipInfo objects."""
    source.seek(offset)
    end = offset + size
    for _ in range(count):
        header = source.read(_CENTRAL.size)
        if len(header) != _CENTRAL.size or not header.startswith(b"PK\x01\x02"):
            raise PackageError("ZIP central directory entry count mismatch")
        record = _CENTRAL.unpack(header)
        compressed, expanded, name_length, extra_length, comment_length, disk = record[8:14]
        if disk:
            raise PackageError("Multi-disk ZIP entry is not supported")
        if 0xFFFFFFFF in (compressed, expanded, record[-1]):
            raise PackageError("ZIP64 entry is not supported")
        next_record = source.tell() + name_length + extra_length + comment_length
        if next_record > end:
            raise PackageError("ZIP central directory record exceeds declared size")
        source.seek(next_record)
    if source.tell() != end:
        raise PackageError("ZIP central directory entry count mismatch")


@contextmanager
def open_checked_zip(path: Path, limits: ArchiveLimits) -> Iterator[ZipFile]:
    """Open one controlled-storage file and enforce manifest bounds before any extraction."""
    try:
        directory, size = safe_stat(path)
        if directory:
            raise PackageError("Expected a regular ZIP archive file")
        limits.check_archive(size)
        with path.open("rb") as source:
            count = _central_count(source, size, limits)
            with ZipFile(source, "r", allowZip64=False) as archive:
                if len(archive.infolist()) != count:
                    raise PackageError("ZIP central directory entry count mismatch")
                yield archive
    except (BadZipFile, OSError, EOFError, UnicodeError, RuntimeError, zlib.error) as error:
        raise PackageError(f"Cannot read ZIP archive: {error}") from error


def _entry_type(info: ZipInfo) -> bool:
    directory = info.orig_filename.endswith("/")
    file_type = stat.S_IFMT(info.external_attr >> 16)
    if file_type not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
        raise PackageError(f"Unsafe ZIP entry type: {info.orig_filename!r}")
    if info.external_attr & 0x400 or (info.external_attr & 0x10 and not directory):
        raise PackageError(f"Unsafe ZIP entry type or directory attributes: {info.orig_filename!r}")
    if directory and info.file_size:
        raise PackageError(f"Non-empty directory entry: {info.orig_filename!r}")
    return directory


def _check_entry_limits(info: ZipInfo, limits: ArchiveLimits, *, metadata: bool = False) -> None:
    try:
        limits.check_entry(info.file_size, info.compress_size, metadata=metadata)
    except PackageError as error:
        raise PackageError(f"{info.filename!r}: {error}") from error


def _check_info(info: ZipInfo, limits: ArchiveLimits) -> bool:
    if info.orig_filename != info.filename:
        raise PackageError(f"Invalid or normalized ZIP entry path: {info.orig_filename!r}")
    if info.flag_bits & (0x1 | 0x40):
        raise PackageError(f"Encrypted ZIP entry is not supported: {info.filename!r}")
    if info.compress_type not in SUPPORTED_COMPRESSION:
        raise PackageError(f"Unsupported ZIP compression: {info.filename!r}")
    if info.extract_version >= 45:
        raise PackageError(f"ZIP64 or newer ZIP feature is not supported: {info.filename!r}")
    _check_entry_limits(info, limits)
    return _entry_type(info)


def _read_metadata(archive: ZipFile, info: ZipInfo, limits: ArchiveLimits, kind: str) -> str:
    _check_entry_limits(info, limits, metadata=True)
    output = io.BytesIO()
    with archive.open(info) as source:
        copy_exact(source, output, info.file_size)
    data = output.getvalue()
    encoding = "ascii"
    if kind == VERSION_FILE:
        # Common Windows text-editor BOMs. The decoded label is still validated as ASCII.
        if data.startswith(BOM_UTF8):
            encoding = "utf-8-sig"
        elif data.startswith((BOM_UTF16_LE, BOM_UTF16_BE)):
            encoding = "utf-16"
    try:
        return data.decode(encoding)
    except UnicodeError as error:
        raise PackageError(
            f"Unsupported metadata encoding: {info.filename!r}; expected {encoding}"
        ) from error


@dataclass(frozen=True)
class InspectedArchive:
    plan: PackagePlan
    payload: tuple[tuple[PayloadEntry, ZipInfo], ...]


def _metadata_kind(path: str, stem: str, root: str) -> str:
    key = path.casefold()
    if key == VERSION_FILE.casefold():
        return VERSION_FILE
    if key in {
        README_FILE.casefold(),
        DESCRIPTION_FILE.casefold(),
        f"{stem}.txt".casefold(),
        f"{root}.txt".casefold(),
    }:
        return README_FILE
    raise PackageError(f"Unrecognized root entry or incorrect mod root: {path!r}")


@dataclass(frozen=True)
class _Member:
    path: str
    directory: bool
    info: ZipInfo


def validated_members(archive: ZipFile, limits: ArchiveLimits) -> list[_Member]:
    """Validate the complete manifest independently of any package root."""
    index = PathIndex(limits.max_entries)
    members: list[_Member] = []
    total = 0
    for info in archive.infolist():
        directory = _check_info(info, limits)
        path = info.orig_filename.removesuffix("/") if directory else info.orig_filename
        index.add(path, directory)
        total += info.file_size
        limits.check_total(total)
        if directory:
            with archive.open(info) as stream:
                copy_exact(stream, io.BytesIO(), 0)
        members.append(_Member(path, directory, info))
    return members


def _validated_members(archive: ZipFile, limits: ArchiveLimits) -> tuple[str, list[_Member]]:
    members = validated_members(archive, limits)
    roots = {m.path.split("/", 1)[0] for m in members if m.directory or "/" in m.path}
    if len(roots) != 1:
        raise PackageError("Archive must contain exactly one installable root folder.")
    return next(iter(roots)), members


def inspect_archive(
    archive: ZipFile, stem: str, target: TargetProfile, limits: ArchiveLimits
) -> InspectedArchive:
    # Filename validation still applies, even if the container was renamed on disk.
    PackageMetadata(stem, target)
    root, members = _validated_members(archive, limits)
    PackageMetadata(root, target)
    payload: list[tuple[PayloadEntry, ZipInfo]] = []
    values: dict[str, str] = {}
    for member in members:
        path, directory, info = member.path, member.directory, member.info
        if path == root and directory:
            continue
        if path.startswith(f"{root}/"):
            entry = PayloadEntry(path[len(root) + 1 :], directory, info.file_size)
            payload.append((entry, info))
            continue
        kind = _metadata_kind(path, stem, root)
        if kind in values:
            raise PackageError(f"Ambiguous root metadata: {info.filename!r}")
        values[kind] = _read_metadata(archive, info, limits, kind)

    metadata = PackageMetadata(root, target, values.get(VERSION_FILE), values.get(README_FILE))
    plan = PackagePlan(metadata, tuple(entry for entry, _ in payload))
    # Actual archive entry count already checked; regenerated manifests may add an explicit root.
    return InspectedArchive(plan, tuple(payload))
