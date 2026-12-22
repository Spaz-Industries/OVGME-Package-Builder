"""Bounded classic ZIP writer, including offsets above Python zipfile's 2 GiB limit."""

from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path
from stat import S_IFDIR, S_IFREG
from zipfile import ZIP_STORED
from zlib import crc32

from stream_zip import NO_COMPRESSION_32, ZIP_32, Method, ZipError, stream_zip

from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackagePlan
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.filesystem import (
    CHUNK_SIZE,
    LimitedArchiveFile,
    iter_exact,
    safe_stat,
)

type Member = tuple[str, datetime, int, Method, Iterable[bytes]]


def _file_chunks(path: Path, size: int) -> Iterator[bytes]:
    with path.open("rb") as source:
        yield from iter_exact(source, size)


def _method(path: Path, size: int, compression: int) -> Method:
    if compression != ZIP_STORED:
        return ZIP_32
    # The stored method requires a known CRC and size for a classic local header.
    # Read in bounded chunks; the writer checks the CRC again during the second pass.
    checksum = 0
    for chunk in _file_chunks(path, size):
        checksum = crc32(chunk, checksum)
    return NO_COMPRESSION_32(size, checksum)


def _members(root: Path, plan: PackagePlan, compression: int) -> Iterator[Member]:
    stamp = datetime.now()
    stem = plan.metadata.name
    directory_mode = S_IFDIR | 0o755
    file_mode = S_IFREG | 0o644
    yield f"{stem}/", stamp, directory_mode, NO_COMPRESSION_32(0, 0), ()
    for name, data in plan.metadata.metadata_files().items():
        method = NO_COMPRESSION_32(len(data), crc32(data)) if compression == ZIP_STORED else ZIP_32
        yield name, stamp, file_mode, method, (data,)
    for entry in plan.entries:
        path = root.joinpath(*entry.path.split("/"))
        directory, size = safe_stat(path)
        if directory != entry.directory or size != entry.size:
            raise PackageError(f"Payload changed while building: {entry.path!r}")
        name = f"{stem}/{entry.path}"
        if directory:
            yield f"{name}/", stamp, directory_mode, NO_COMPRESSION_32(0, 0), ()
        else:
            yield name, stamp, file_mode, _method(path, size, compression), _file_chunks(path, size)


def write_classic_zip(
    destination: Path, root: Path, plan: PackagePlan, limits: ArchiveLimits, compression: int
) -> None:
    """Always request 32-bit ZIP methods; never upgrade to ZIP64."""
    try:
        with LimitedArchiveFile(destination, limits) as staged:
            for chunk in stream_zip(
                _members(root, plan, compression), chunk_size=CHUNK_SIZE, extended_timestamps=False
            ):
                staged.write(chunk)
    except ZipError as error:
        raise PackageError(f"Cannot build classic ZIP: {type(error).__name__}") from error
