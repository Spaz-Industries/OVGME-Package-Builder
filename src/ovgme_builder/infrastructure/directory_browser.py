"""Read-only folder navigation for the CSRF-protected local archive library."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.filesystem import safe_stat
from ovgme_builder.infrastructure.local_paths import directory, key, overlaps


@dataclass(frozen=True)
class FolderChoice:
    name: str
    path: str


@dataclass(frozen=True)
class FolderListing:
    path: str
    parent: str
    selectable: bool
    folders: tuple[FolderChoice, ...]


def _volumes() -> tuple[Path, ...]:
    if sys.platform == "win32":
        import ctypes

        kind = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        kind.argtypes = [ctypes.c_wchar_p]
        kind.restype = ctypes.c_uint
        # Fixed and removable local volumes only; do not probe mapped network drives.
        return tuple(Path(drive) for drive in os.listdrives() if kind(drive) in (2, 3))
    return (Path("/"),)


def _inside(candidate: Path, protected: tuple[Path, ...]) -> bool:
    value = key(candidate)
    return any(value == key(root) or value.startswith(key(root) + "/") for root in protected)


def _children(root: Path, protected: tuple[Path, ...]) -> tuple[FolderChoice, ...]:
    result: list[FolderChoice] = []
    try:
        for count, child in enumerate(root.iterdir(), 1):
            if count > 20_000:
                raise PackageError(
                    "This folder contains too many entries. Enter the path directly."
                )
            try:
                if _inside(child, protected) or not safe_stat(child)[0]:
                    continue
            except (OSError, PackageError):
                continue
            result.append(FolderChoice(child.name, str(child)))
    except OSError as error:
        raise PackageError("Cannot list this directory. Choose another folder.") from error
    return tuple(sorted(result, key=lambda item: item.name.casefold()))


def browse_folder(value: str, protected: tuple[Path, ...]) -> FolderListing:
    if len(value) > 1024:
        raise PackageError("Directory path is too long.")
    volumes = _volumes()
    if not value:
        return FolderListing(
            "",
            "",
            False,
            tuple(FolderChoice(str(volume), str(volume)) for volume in volumes),
        )
    requested = Path(value)
    if key(Path(requested.anchor)) not in {key(volume) for volume in volumes}:
        raise PackageError("Select a local fixed or removable drive.")
    root = directory(value, allow_root=True)
    if _inside(root, protected):
        raise PackageError("Protected workspace or deployment directories cannot be browsed.")
    is_volume = root == Path(root.anchor)
    selectable = not is_volume and not any(overlaps(root, path) for path in protected)
    return FolderListing(
        str(root),
        "" if is_volume else str(root.parent),
        selectable,
        _children(root, protected),
    )
