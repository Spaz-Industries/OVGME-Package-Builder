import stat
import zipfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from ovgme_builder.application.packages import PackageService
from ovgme_builder.domain.limits import CLASSIC_ZIP_MAX, ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine


def payload(root: Path) -> Path:
    root.mkdir()
    (root / "Mods/aircraft/Example/empty").mkdir(parents=True)
    (root / "Mods/aircraft/Example/entry.lua").write_bytes(b"example\x00bytes")
    (root / "README.txt").write_bytes(b"payload readme")
    return root


def synthetic_zip(path: Path, entries: list[tuple[str | ZipInfo, bytes]]) -> Path:
    with ZipFile(path, "w", compression=ZIP_STORED) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return path


@pytest.mark.parametrize("target", list(TargetProfile))
@pytest.mark.parametrize("compression", [ZIP_STORED, ZIP_DEFLATED])
def test_roundtrip_and_preview(tmp_path: Path, target: TargetProfile, compression: int) -> None:
    root = payload(tmp_path / "payload")
    engine = ZipPackageEngine(compression=compression)
    service = PackageService(engine.preview, engine.export, engine.import_archive)
    metadata = PackageMetadata("Example Aircraft", target, "1.2.3", "Description", "Person")
    plan = service.preview(root, metadata)
    path = service.export(root, metadata, tmp_path)
    assert path.name == "Example Aircraft.zip"
    with ZipFile(path) as z:
        assert tuple(z.namelist()) == plan.archive_names
        assert z.read("VERSION.txt") == b"1.2.3"
        assert z.read("README.txt") == b"Author: Person\n\nDescription"
        assert z.testzip() is None
    dest = tmp_path / "imported"
    imported = service.import_archive(path, target, dest)
    assert imported.metadata.target == target
    assert imported.metadata.description == "Author: Person\n\nDescription"
    assert (dest / "Mods/aircraft/Example/entry.lua").read_bytes() == b"example\x00bytes"
    assert (dest / "README.txt").read_bytes() == b"payload readme"
    assert (dest / "Mods/aircraft/Example/empty").is_dir()
    assert (root / "README.txt").read_bytes() == b"payload readme"
    second = tmp_path / "second"
    second.mkdir()
    rebuilt = service.export(dest, imported.metadata, second)
    with ZipFile(path) as first, ZipFile(rebuilt) as last:
        assert first.namelist() == last.namelist()
        assert all(first.read(name) == last.read(name) for name in first.namelist())


@pytest.mark.parametrize("description", ["readme.txt", "DESCRIPTION.TXT", "Demo.txt"])
def test_legacy_metadata_and_implicit_directories(tmp_path: Path, description: str) -> None:
    path = synthetic_zip(
        tmp_path / "Demo.zip",
        [("Demo/Mods/a.lua", b"hello"), (description, b"legacy"), ("version.txt", b"1.2\r\n")],
    )
    plan = ZipPackageEngine().import_archive(path, TargetProfile.SAVED_GAMES, tmp_path / "import")
    assert plan.metadata.version == "1.2"
    assert plan.metadata.description == "legacy"
    assert (tmp_path / "import/Mods/a.lua").read_bytes() == b"hello"


def test_four_component_version_roundtrip(tmp_path: Path) -> None:
    stem = "Synthetic-Components-1.0.0.0-OVGME"
    content = b"synthetic input file"
    path = synthetic_zip(
        tmp_path / f"{stem}.zip",
        [
            ("README.TXT", b"Test description"),
            ("VERSION.TXT", b"1.0.0.0"),
            (f"{stem}/", b""),
            (f"{stem}/Config/Input/", b""),
            (f"{stem}/Config/Input/test.lua", content),
        ],
    )
    engine = ZipPackageEngine()
    destination = tmp_path / "imported"
    imported = engine.import_archive(path, TargetProfile.SAVED_GAMES, destination)
    assert imported.metadata.version == "1.0.0.0"
    assert imported.metadata.description == "Test description"
    assert (destination / "Config/Input/test.lua").read_bytes() == content
    output = tmp_path / "output"
    output.mkdir()
    rebuilt = engine.export(destination, imported.metadata, output)
    with ZipFile(rebuilt) as archive:
        assert archive.read("VERSION.txt") == b"1.0.0.0"
        assert archive.read(f"{stem}/Config/Input/test.lua") == content
        assert archive.testzip() is None
    with ZipFile(path) as archive:
        assert archive.read("VERSION.TXT") == b"1.0.0.0"


def test_accepts_unversioned_import(tmp_path: Path) -> None:
    path = synthetic_zip(tmp_path / "Demo.zip", [("Demo/a", b"a")])
    plan = ZipPackageEngine().import_archive(path, TargetProfile.INSTALLATION, tmp_path / "out")
    assert plan.metadata.version is None
    assert plan.metadata.description is None


@pytest.mark.parametrize(
    "entries",
    [
        [("Wrong/a", b"a"), ("Demo/a", b"b")],
        [("Demo/a", b"a"), ("demo/b", b"b")],
        [("Demo/../outside", b"a")],
        [("Demo/a", b"a"), ("Demo/A", b"b")],
        [("Demo/Mods/a", b"a"), ("Demo/mods/b", b"b")],
        [("Demo/a", b"a"), ("Demo/a/b", b"b")],
        [("Demo/C:/a", b"a")],
        [("Demo/CON.txt", b"a")],
        [("/Demo/a", b"a")],
        [("Demo/a", b"a"), ("unexpected.txt", b"x")],
        [("Demo/a", b"a"), ("README.txt", b"x"), ("description.txt", b"y")],
        [("Demo/a", b"a"), ("VERSION.txt", b"v1\x00")],
        [("Demo/a", b"a"), ("VERSION.txt", b"\xff")],
        [("Demo/a", b"a"), ("README.txt", b"\xff")],
        [("Demo/", b"")],
        [("Demo", b"a")],
        [("Demo/x/", b"x")],
    ],
)
def test_invalid_import_is_atomic(
    tmp_path: Path, entries: list[tuple[str | ZipInfo, bytes]]
) -> None:
    path = synthetic_zip(tmp_path / "Demo.zip", entries)
    out = tmp_path / "out"
    with pytest.raises(PackageError):
        ZipPackageEngine().import_archive(path, TargetProfile.SAVED_GAMES, out)
    assert not out.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Demo.zip"]


def test_reject_symlink_entry(tmp_path: Path) -> None:
    link = ZipInfo("Demo/link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    path = synthetic_zip(tmp_path / "Demo.zip", [(link, b"../outside")])
    with pytest.raises(PackageError, match="entry type"):
        ZipPackageEngine().import_archive(path, TargetProfile.SAVED_GAMES, tmp_path / "out")


def test_limits_and_corrupt_payload(tmp_path: Path) -> None:
    path = synthetic_zip(tmp_path / "Demo.zip", [("Demo/a", b"abcdefghijkl")])
    with pytest.raises(PackageError, match="size"):
        ZipPackageEngine(ArchiveLimits(max_file_bytes=5)).import_archive(
            path, TargetProfile.SAVED_GAMES, tmp_path / "out"
        )
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"abcdefghijkl", b"abcdefghijkm"))
    with pytest.raises(PackageError, match="CRC"):
        ZipPackageEngine().import_archive(path, TargetProfile.SAVED_GAMES, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_export_and_import_never_overwrite(tmp_path: Path) -> None:
    root = payload(tmp_path / "payload")
    engine = ZipPackageEngine()
    metadata = PackageMetadata("Demo", TargetProfile.SAVED_GAMES)
    path = engine.export(root, metadata, tmp_path)
    data = path.read_bytes()
    with pytest.raises(PackageError, match="exists"):
        engine.export(root, metadata, tmp_path)
    assert path.read_bytes() == data
    with pytest.raises(PackageError, match="exists"):
        engine.import_archive(path, TargetProfile.SAVED_GAMES, root)


def test_export_output_inside_payload_rejected(tmp_path: Path) -> None:
    root = payload(tmp_path / "payload")
    with pytest.raises(PackageError, match="inside"):
        ZipPackageEngine().export(root, PackageMetadata("Demo", TargetProfile.SAVED_GAMES), root)


def test_engine_import_does_not_load_flask() -> None:
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import ovgme_builder.infrastructure.zip_engine; "
            "assert 'flask' not in sys.modules",
        ],
        check=True,
    )


def test_default_limits_accept_reported_large_mod() -> None:
    limits = ArchiveLimits()
    size = round(3.09 * 1024**3)
    limits.check_total(size)
    limits.check_archive(size)
    limits.check_entry(size, size)
    limits.check_count(662 + 71 + 2)
    with pytest.raises(PackageError, match="size exceeds limit"):
        limits.check_archive(CLASSIC_ZIP_MAX + 1)
    with pytest.raises(PackageError, match="Total expanded size exceeds limit"):
        limits.check_total(limits.max_total_bytes + 1)
    with pytest.raises(PackageError, match="Entry size exceeds limit"):
        limits.check_entry(limits.max_file_bytes + 1, limits.max_file_bytes + 1)


@pytest.mark.parametrize("compression", [ZIP_STORED, ZIP_DEFLATED])
def test_export_does_not_use_python_zip64_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compression: int
) -> None:
    # Exercise the same writer path that must cross the historical 2 GiB boundary,
    # without creating multi-gigabyte CI fixtures.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 100)
    root = tmp_path / "payload"
    root.mkdir()
    (root / "first.dat").write_bytes(bytes(range(256)))
    (root / "later.txt").write_bytes(b"later")
    engine = ZipPackageEngine(compression=compression)
    archive_path = engine.export(root, PackageMetadata("Demo", TargetProfile.SAVED_GAMES), tmp_path)
    with ZipFile(archive_path) as archive:
        assert archive.getinfo("Demo/later.txt").header_offset > zipfile.ZIP64_LIMIT
        assert all(info.extract_version < 45 for info in archive.infolist())
        assert archive.testzip() is None
    imported = tmp_path / "imported"
    engine.import_archive(archive_path, TargetProfile.SAVED_GAMES, imported)
    assert (imported / "first.dat").read_bytes() == bytes(range(256))
    assert (imported / "later.txt").read_bytes() == b"later"


def test_writer_rejects_same_size_changed_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Iterator

    from ovgme_builder.infrastructure import zip_writer

    root = tmp_path / "payload"
    root.mkdir()
    (root / "a").write_bytes(b"x")
    original = zip_writer._file_chunks
    calls = 0

    def changing_chunks(path: Path, size: int) -> Iterator[bytes]:
        nonlocal calls
        calls += 1
        if calls == 2:
            path.write_bytes(b"y")
        yield from original(path, size)

    monkeypatch.setattr(zip_writer, "_file_chunks", changing_chunks)
    with pytest.raises(PackageError, match="CRC32IntegrityError"):
        ZipPackageEngine().export(
            root, PackageMetadata("Demo", TargetProfile.SAVED_GAMES), tmp_path
        )
    assert not (tmp_path / "Demo.zip").exists()
    assert not list(tmp_path.glob(".ovgme-build-*"))


@pytest.mark.parametrize(
    ("filename", "root", "version", "expected"),
    [
        ("f-22a.zip", "f-22a", b" v1.0 Beta \r\n", "v1.0 Beta"),
        (
            "F-8E Crusader-1.1.1-DCS-2.9.34-Hotfix.zip",
            "F-8E Crusader",
            b"1.1.1-DCS-2.9.34-Hotfix",
            "1.1.1-DCS-2.9.34-Hotfix",
        ),
        ("F111C-20260219T080458Z-1-001.zip", "F111C", b"1.0.0.0", "1.0.0.0"),
        ("Demo.zip", "demo", b"\xef\xbb\xbfv2.5\r\n", "v2.5"),
        ("Renamed.zip", "Original", "v2.5\r\nHotfix".encode("utf-16"), "v2.5\nHotfix"),
        ("Unversioned.zip", "Unversioned", b" \t\n", None),
    ],
)
def test_legacy_version_and_renamed_container_roundtrip(
    tmp_path: Path, filename: str, root: str, version: bytes, expected: str | None
) -> None:
    source = synthetic_zip(
        tmp_path / filename,
        [
            ("VERSION.txt", version),
            (root + ".txt", b"Legacy description"),
            (root + "/UnitPayloads/test.lua", b"data"),
        ],
    )
    before = source.read_bytes()
    engine = ZipPackageEngine()
    destination = tmp_path / "imported"
    imported = engine.import_archive(source, TargetProfile.GENERIC, destination)
    assert imported.metadata.name == root
    assert imported.metadata.version == expected
    assert imported.metadata.description == "Legacy description"
    assert (destination / "UnitPayloads/test.lua").read_bytes() == b"data"
    assert not (destination / "VERSION.txt").exists()
    output = tmp_path / "output"
    output.mkdir()
    rebuilt = engine.export(destination, imported.metadata, output)
    assert rebuilt.name == root + ".zip"
    with ZipFile(rebuilt) as archive:
        assert archive.read(root + "/UnitPayloads/test.lua") == b"data"
        if expected is None:
            assert "VERSION.txt" not in archive.namelist()
        else:
            assert archive.read("VERSION.txt") == expected.encode("ascii")
    assert source.read_bytes() == before


def test_renamed_zip_stem_description_alias(tmp_path: Path) -> None:
    path = synthetic_zip(
        tmp_path / "Renamed.zip", [("Renamed.txt", b"Notes"), ("Actual/entry", b"x")]
    )
    plan = ZipPackageEngine().import_archive(path, TargetProfile.GENERIC, tmp_path / "out")
    assert plan.metadata.name == "Actual"
    assert plan.metadata.description == "Notes"


@pytest.mark.parametrize(
    "entries",
    [
        [("Actual/file", b"x"), ("Other/", b"")],
        [("Actual/file", b"x"), ("Renamed.txt", b"one"), ("Actual.txt", b"two")],
        [("Actual/file", b"x"), ("unrecognized.bin", b"unsafe extra")],
        [("Actual/file", b"x"), ("actual/file2", b"y")],
        [("Actual/../bad", b"x")],
        [("README.txt/file", b"x")],
        [("Actual", b"x"), ("Actual/file", b"y")],
    ],
)
def test_renamed_archive_does_not_allow_ambiguous_or_unsafe_layouts(
    tmp_path: Path, entries: list[tuple[str | ZipInfo, bytes]]
) -> None:
    source = synthetic_zip(tmp_path / "Renamed.zip", entries)
    with pytest.raises(PackageError):
        ZipPackageEngine().import_archive(source, TargetProfile.GENERIC, tmp_path / "out")
    assert not (tmp_path / "out").exists()
