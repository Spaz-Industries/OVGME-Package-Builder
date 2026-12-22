import pytest

from ovgme_builder.domain.package import (
    PackageMetadata,
    PackagePlan,
    PayloadEntry,
    TargetProfile,
)
from ovgme_builder.domain.paths import PackageError, PathIndex, path_parts


@pytest.mark.parametrize(
    "version",
    [
        "0",
        "1.2",
        "01.2.003",
        "10.23.456",
        "1.0.0.0",
        "01.02.003.0004",
        "v1",
        "1.2.3.4.5",
        "1.2-beta",
        "1.1.1-DCS-2.9.34-Hotfix",
        "Release candidate 1",
        "1.1\nDCS hotfix",
        None,
    ],
)
def test_valid_versions(version: str | None) -> None:
    metadata = PackageMetadata("Example Aircraft", TargetProfile.SAVED_GAMES, version)
    assert metadata.version == version
    if version is not None:
        assert metadata.metadata_files()["VERSION.txt"] == version.encode("ascii")


@pytest.mark.parametrize("version", ["１", "1\x00", "1\x1f", "1\x7f"])
def test_invalid_versions(version: str) -> None:
    with pytest.raises(PackageError, match="version"):
        PackageMetadata("Demo", TargetProfile.SAVED_GAMES, version)


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "..",
        "CON",
        "con .lua",
        "NUL.txt",
        "COM¹",
        "LPT9",
        "foo.",
        "foo ",
        "a:b",
        "a/b",
        "a\\b",
        "a\x00b",
        "a\x1fb",
        "a|b",
        "README.txt",
        "VERSION.txt",
        "x" * 256,
    ],
)
def test_bad_archive_stems(name: str) -> None:
    with pytest.raises(PackageError):
        PackageMetadata(name, TargetProfile.INSTALLATION)


@pytest.mark.parametrize(
    "path",
    [
        "/a",
        "C:/a",
        "//server/a",
        "a/../b",
        "a//b",
        "a\\b",
        "a/.",
        "a/NUL.txt",
        "a/space ",
        "a/",
        "a\x00b",
    ],
)
def test_bad_paths(path: str) -> None:
    with pytest.raises(PackageError):
        path_parts(path)


def test_plan_is_canonical_and_profile_independent() -> None:
    entries = (
        PayloadEntry("Mods/aircraft/Example/entry.lua", size=9),
        PayloadEntry("Mods/empty", True),
    )
    saved = PackagePlan(
        PackageMetadata("Demo", TargetProfile.SAVED_GAMES, "1.2", "Information", "Author"), entries
    )
    installed = PackagePlan(
        PackageMetadata("Demo", TargetProfile.INSTALLATION, "1.2", "Information", "Author"), entries
    )
    assert saved.archive_names == installed.archive_names
    for target in TargetProfile:
        plan = PackagePlan(PackageMetadata("Demo", target, "1.2", "Information", "Author"), entries)
        assert plan.archive_names == saved.archive_names
        assert plan.metadata.metadata_files() == saved.metadata.metadata_files()
    assert saved.archive_names == (
        "Demo/",
        "VERSION.txt",
        "README.txt",
        "Demo/Mods/aircraft/Example/entry.lua",
        "Demo/Mods/empty/",
    )
    assert saved.metadata.metadata_files()["README.txt"] == b"Author: Author\n\nInformation"


@pytest.mark.parametrize("description", ["café", "hi\x00", "hi\x01"])
def test_unsupported_metadata(description: str) -> None:
    with pytest.raises(PackageError, match="ASCII"):
        PackageMetadata("Demo", TargetProfile.SAVED_GAMES, description=description)


@pytest.mark.parametrize(
    "second,directory",
    [("Mods/A", False), ("mods/B", False), ("Mods/a/sub", False), ("Mods/A", True)],
)
def test_path_collisions(second: str, directory: bool) -> None:
    index = PathIndex()
    index.add("Mods/A", False)
    with pytest.raises(PackageError):
        index.add(second, directory)


def test_explicit_directory_can_follow_implicit_one() -> None:
    index = PathIndex()
    index.add("Mods/a", False)
    index.add("Mods", True)
    with pytest.raises(PackageError, match="duplicate"):
        index.add("Mods", True)


def test_empty_plan_rejected() -> None:
    with pytest.raises(PackageError, match="payload"):
        PackagePlan(
            PackageMetadata("Demo", TargetProfile.SAVED_GAMES), (PayloadEntry("Mods", True),)
        )


def test_directory_cannot_have_bytes() -> None:
    with pytest.raises(PackageError, match="size"):
        PayloadEntry("Mods", True, 42)


def test_implicit_path_quota() -> None:
    index = PathIndex(max_paths=3)
    index.add("Mods/aircraft/a", False)
    with pytest.raises(PackageError, match="implicit folders"):
        index.add("Mods/aircraft/b", False)


def test_invalid_profile_and_multiline_author() -> None:
    from typing import cast

    with pytest.raises(PackageError, match="profile"):
        PackageMetadata("Demo", cast(TargetProfile, "unknown"))
    with pytest.raises(PackageError, match="single line"):
        PackageMetadata("Demo", TargetProfile.SAVED_GAMES, author="a\nb")


@pytest.mark.parametrize("path", ["a/" * 65 + "b", "a" * 4097, "\ud800"])
def test_large_or_invalid_unicode_paths(path: str) -> None:
    with pytest.raises(PackageError):
        path_parts(path)


def test_case_and_unicode_collision() -> None:
    index = PathIndex()
    index.add("café/a", False)
    with pytest.raises(PackageError, match="collision"):
        index.add("cafe\u0301/b", False)


def test_author_only_metadata_and_no_metadata() -> None:
    assert PackageMetadata("Demo", TargetProfile.SAVED_GAMES, author="A").metadata_files() == {
        "README.txt": b"Author: A"
    }
    assert PackageMetadata("Demo", TargetProfile.SAVED_GAMES).metadata_files() == {}


@pytest.mark.parametrize(
    ("provided", "expected"),
    [("", None), (" \t\r\n", None), (" v1.2 \r\n", "v1.2"), ("1\r\nHotfix", "1\nHotfix")],
)
def test_version_text_normalization(provided: str, expected: str | None) -> None:
    metadata = PackageMetadata("Demo", TargetProfile.GENERIC, provided)
    assert metadata.version == expected
