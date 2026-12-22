"""Explicitly selected local directories; conservative Windows-compatible comparisons."""

from pathlib import Path

from ovgme_builder.domain.paths import PackageError, windows_key
from ovgme_builder.infrastructure.filesystem import directory_chain


def directory(value: str, *, allow_root: bool = False) -> Path:
    path = Path(value)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or (not allow_root and path == Path(path.anchor))
    ):
        raise PackageError("Select an existing absolute directory, not a drive or filesystem root.")
    if path.drive.startswith("\\\\"):
        raise PackageError("Network and device paths are not supported.")
    try:
        directory_chain(path)
    except OSError as error:
        raise PackageError("Directory does not exist or is inaccessible.") from error
    return path.resolve()


def key(path: Path) -> str:
    return windows_key(path.as_posix().rstrip("/"))


def overlaps(first: Path, second: Path) -> bool:
    a, b = key(first), key(second)
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def separate(first: Path, second: Path) -> None:
    if overlaps(first, second):
        raise PackageError(
            "The selected directory overlaps protected workspace or archive storage."
        )
