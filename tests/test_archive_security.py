"""Synthetic attack and failure fixtures; never use real DCS files."""

import io
import os
import struct
from pathlib import Path
from typing import Any
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from ovgme_builder.domain.limits import CLASSIC_ZIP_MAX, ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.filesystem import copy_exact
from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine


def simple_zip(path: Path, name: str = "Demo/a", data: bytes = b"payload") -> Path:
    with ZipFile(path, "w") as archive:
        archive.writestr(name, data)
    return path


def reject(path: Path, *, limits: ArchiveLimits | None = None, match: str) -> None:
    destination = path.parent / "destination"
    with pytest.raises(PackageError, match=match):
        ZipPackageEngine(limits).import_archive(path, TargetProfile.SAVED_GAMES, destination)
    assert not destination.exists()
    assert not list(path.parent.glob(".ovgme-import-*"))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_ratio": 0},
        {"max_archive_bytes": CLASSIC_ZIP_MAX + 1},
        {"max_file_bytes": CLASSIC_ZIP_MAX + 1},
        {"max_total_bytes": CLASSIC_ZIP_MAX + 1},
        {"max_entries": 65_535},
    ],
)
def test_invalid_limits(kwargs: dict[str, Any]) -> None:
    with pytest.raises(PackageError):
        ArchiveLimits(**kwargs)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"max_archive_bytes": 20}, "archive size"),
        ({"max_central_bytes": 20}, "central directory size"),
        ({"max_total_bytes": 2}, "Total expanded"),
        ({"max_file_bytes": 2}, "Entry size"),
        ({"max_entries": 1}, "entry count"),
    ],
)
def test_archive_limits(tmp_path: Path, kwargs: dict[str, Any], match: str) -> None:
    path = simple_zip(tmp_path / "Demo.zip", "Demo/implicit/payload")
    reject(path, limits=ArchiveLimits(**kwargs), match=match)


def test_metadata_size_limit(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("Demo/a", b"a")
        archive.writestr("README.txt", b"description")
    reject(path, limits=ArchiveLimits(max_metadata_bytes=4), match="Entry size")


@pytest.mark.parametrize(
    ("offset", "value", "match"),
    [
        (4, 1, "Multi-disk"),
        (8, 65_535, "ZIP64|Multi-disk"),
        (10, 2, "Multi-disk"),
        (20, 1, "end record"),
        (16, 0, "ZIP layout"),
    ],
)
def test_bad_end_record(tmp_path: Path, offset: int, value: int, match: str) -> None:
    path = simple_zip(tmp_path / "Demo.zip")
    data = bytearray(path.read_bytes())
    start = data.rfind(b"PK\x05\x06")
    struct.pack_into("<H", data, start + offset, value)
    reject_path = path
    reject_path.write_bytes(data)
    reject(reject_path, match=match)


def test_declared_count_mismatch_and_zip64_end_record(tmp_path: Path) -> None:
    path = simple_zip(tmp_path / "Demo.zip")
    original = path.read_bytes()
    for count, message in [(2, "entry count mismatch"), (65_535, "ZIP64")]:
        data = bytearray(original)
        start = data.rfind(b"PK\x05\x06")
        struct.pack_into("<HH", data, start + 8, count, count)
        path.write_bytes(data)
        reject(path, match=message)


def test_invalid_zip_and_extension(tmp_path: Path) -> None:
    bad = tmp_path / "Demo.zip"
    bad.write_bytes(b"not a zip")
    reject(bad, match="end record")
    reject(simple_zip(tmp_path / "Demo.tar"), match="extension")


@pytest.mark.parametrize("bad_name", [b"Demo/a\\b", b"Demo/a\x00b"])
def test_malformed_raw_zip_paths(tmp_path: Path, bad_name: bytes) -> None:
    path = simple_zip(tmp_path / "Demo.zip", "Demo/a/b")
    path.write_bytes(path.read_bytes().replace(b"Demo/a/b", bad_name))
    reject(path, match="path|character")


def test_encrypted_flag(tmp_path: Path) -> None:
    path = simple_zip(tmp_path / "Demo.zip")
    data = bytearray(path.read_bytes())
    local = data.index(b"PK\x03\x04")
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<H", data, local + 6, 1)
    struct.pack_into("<H", data, central + 8, 1)
    path.write_bytes(data)
    reject(path, match="Encrypted")


def test_unsupported_compression_and_zip64(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    with ZipFile(path, "w", compression=ZIP_BZIP2) as archive:
        archive.writestr("Demo/a", b"a")
    reject(path, match="compression")
    with ZipFile(path, "w") as archive, archive.open("Demo/a", "w", force_zip64=True) as stream:
        stream.write(b"a")
    reject(path, match="ZIP64")
    with pytest.raises(PackageError, match="compression"):
        ZipPackageEngine(compression=ZIP_BZIP2)


def test_dos_reparse_flag(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    info = ZipInfo("Demo/a")
    info.external_attr = 0x400
    with ZipFile(path, "w") as archive:
        archive.writestr(info, b"a")
    reject(path, match="entry type")


def test_expansion_ratio_import_and_export(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    content = b"x" * 50_000
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Demo/a", content)
    limits = ArchiveLimits(max_ratio=2)
    reject(path, limits=limits, match="ratio")
    path.unlink()
    root = tmp_path / "payload"
    root.mkdir()
    (root / "a").write_bytes(content)
    with pytest.raises(PackageError, match="ratio"):
        ZipPackageEngine(limits, compression=ZIP_DEFLATED).export(
            root, PackageMetadata("Demo", TargetProfile.SAVED_GAMES), tmp_path
        )
    assert not path.exists()
    assert not list(tmp_path.glob(".ovgme-build-*"))


def test_hardlinked_payload_and_non_directory(tmp_path: Path) -> None:
    root = tmp_path / "payload"
    root.mkdir()
    source = root / "a"
    source.write_bytes(b"a")
    engine = ZipPackageEngine()
    metadata = PackageMetadata("Demo", TargetProfile.SAVED_GAMES)
    with pytest.raises(PackageError, match="directory"):
        engine.preview(source, metadata)
    os.link(source, root / "b")
    with pytest.raises(PackageError, match="single-link"):
        engine.preview(root, metadata)


def test_symlink_payload(tmp_path: Path) -> None:
    root = tmp_path / "payload"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_bytes(b"do not copy")
    try:
        (root / "link").symlink_to(outside)
    except OSError:
        pytest.skip("Host does not permit creating symlinks")
    with pytest.raises(PackageError, match="link"):
        ZipPackageEngine().preview(root, PackageMetadata("Demo", TargetProfile.SAVED_GAMES))


def test_export_source_mutation_cleans_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "payload"
    root.mkdir()
    source = root / "a"
    source.write_bytes(b"a")
    engine = ZipPackageEngine()
    metadata = PackageMetadata("Demo", TargetProfile.SAVED_GAMES)
    preview = engine.preview

    def changing_preview(payload_root: Path, info: PackageMetadata) -> PackagePlan:
        result = preview(payload_root, info)
        source.write_bytes(b"changed")
        return result

    monkeypatch.setattr(engine, "preview", changing_preview)
    with pytest.raises(PackageError, match="changed"):
        engine.export(root, metadata, tmp_path)
    assert not (tmp_path / "Demo.zip").exists()
    assert not list(tmp_path.glob(".ovgme-build-*"))


def test_missing_paths_and_guarded_streams(tmp_path: Path) -> None:
    engine = ZipPackageEngine()
    metadata = PackageMetadata("Demo", TargetProfile.SAVED_GAMES)
    with pytest.raises(PackageError, match="inspect payload"):
        engine.preview(tmp_path / "missing", metadata)
    with pytest.raises(PackageError, match="truncated"):
        copy_exact(io.BytesIO(b"a"), io.BytesIO(), 2)
    with pytest.raises(PackageError, match="exceeds"):
        copy_exact(io.BytesIO(b"ab"), io.BytesIO(), 1)


def test_capped_export_is_not_published(tmp_path: Path) -> None:
    root = tmp_path / "payload"
    root.mkdir()
    (root / "a").write_bytes(b"payload" * 1000)
    with pytest.raises(PackageError, match="archive size"):
        ZipPackageEngine(ArchiveLimits(max_archive_bytes=100)).export(
            root, PackageMetadata("Demo", TargetProfile.SAVED_GAMES), tmp_path
        )
    assert not (tmp_path / "Demo.zip").exists()
    assert not list(tmp_path.glob(".ovgme-build-*"))


def test_duplicate_exact_entries(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr("Demo/a", b"a")
        with pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("Demo/a", b"b")
    reject(path, match="duplicate")


@pytest.mark.parametrize(
    ("offset", "value", "match"),
    [
        (34, 1, "Multi-disk"),
        (24, 0xFFFFFFFF, "ZIP64"),
        (28, 65_535, "record exceeds"),
    ],
)
def test_invalid_central_record(tmp_path: Path, offset: int, value: int, match: str) -> None:
    path = simple_zip(tmp_path / "Demo.zip")
    data = bytearray(path.read_bytes())
    start = data.index(b"PK\x01\x02")
    struct.pack_into("<I" if value == 0xFFFFFFFF else "<H", data, start + offset, value)
    path.write_bytes(data)
    reject(path, match=match)


def test_export_count_and_missing_output_directory(tmp_path: Path) -> None:
    root = tmp_path / "payload"
    root.mkdir()
    (root / "a").write_bytes(b"a")
    (root / "b").write_bytes(b"b")
    metadata = PackageMetadata("Demo", TargetProfile.SAVED_GAMES)
    with pytest.raises(PackageError, match="entry count"):
        ZipPackageEngine(ArchiveLimits(max_entries=1)).preview(root, metadata)
    with pytest.raises(PackageError, match="Cannot build"):
        ZipPackageEngine().export(root, metadata, tmp_path / "missing")
    path = simple_zip(tmp_path / "Demo.zip")
    with pytest.raises(PackageError, match="Cannot import"):
        ZipPackageEngine().import_archive(path, TargetProfile.SAVED_GAMES, tmp_path / "missing/out")


def test_default_highly_compressible_payload_round_trip(tmp_path: Path) -> None:
    # Repetitive texture/cache data can legitimately achieve a ratio above 250:1.
    path = tmp_path / "Demo.zip"
    content = b"\0" * (2 * 1024 * 1024)
    member = "Demo/Textures/blank.dds"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(member, content)
    with ZipFile(path) as archive:
        info = archive.getinfo(member)
        assert 250 < info.file_size / info.compress_size < 1100
    destination = tmp_path / "destination"
    engine = ZipPackageEngine()
    plan = engine.import_archive(path, TargetProfile.SAVED_GAMES, destination)
    assert (destination / "Textures/blank.dds").read_bytes() == content
    output = tmp_path / "output"
    output.mkdir()
    exported = ZipPackageEngine(compression=ZIP_DEFLATED).export(destination, plan.metadata, output)
    with ZipFile(exported) as archive:
        assert archive.read(member) == content


def test_high_ratio_still_respects_absolute_expansion_limits(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Demo/a", b"\0" * 1_000_000)
        archive.writestr("Demo/b", b"\0" * 1_000_000)
    reject(path, limits=ArchiveLimits(max_file_bytes=900_000), match="Entry size")
    reject(path, limits=ArchiveLimits(max_total_bytes=1_500_000), match="Total expanded")


def test_ratio_error_names_entry_and_limit(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Demo/Textures/blank.dds", b"\0" * 1_000_000)
    reject(
        path,
        limits=ArchiveLimits(max_ratio=250),
        match=r"Textures/blank\.dds.*compression ratio.*250:1",
    )


def test_forged_impossible_expansion_is_rejected_before_extraction(tmp_path: Path) -> None:
    path = tmp_path / "Demo.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Demo/a", b"a" * 1000)
    data = bytearray(path.read_bytes())
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, central + 24, 100_000_000)
    path.write_bytes(data)
    reject(path, match=r"Demo/a.*compression ratio.*1,100:1")
