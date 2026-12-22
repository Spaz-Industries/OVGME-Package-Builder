"""Platform-independent Windows-compatible relative-path rules."""

import unicodedata
from dataclasses import dataclass

_INVALID = frozenset('<>:"/\\|?*')
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"}
)


class PackageError(ValueError):
    """A package cannot safely be processed; message identifies the failure."""


def validate_component(name: str) -> None:
    if not name or name in {".", ".."} or name.endswith((".", " ")):
        raise PackageError(f"Unsafe path component: {name!r}")
    if any(char in _INVALID or ord(char) < 32 or ord(char) == 127 for char in name):
        raise PackageError(f"Invalid Windows path character: {name!r}")
    if name.split(".")[0].rstrip(" ").upper() in _RESERVED:
        raise PackageError(f"Reserved Windows device name: {name!r}")
    try:
        units = len(name.encode("utf-16-le")) // 2
    except UnicodeError as error:
        raise PackageError(f"Invalid Unicode path component: {name!r}") from error
    if units > 255:
        raise PackageError(f"Path component exceeds 255 UTF-16 units: {name!r}")


def path_parts(path: str) -> tuple[str, ...]:
    parts = tuple(path.split("/"))
    if len(parts) > 64 or len(path) > 4096:
        raise PackageError("Relative path exceeds nesting or length limit")
    for part in parts:
        validate_component(part)
    return parts


def windows_key(path: str) -> str:
    """Conservative case and Unicode collision key, not a renamed output path."""
    return unicodedata.normalize("NFC", path).casefold()


@dataclass(frozen=True)
class _PathRecord:
    spelling: str
    directory: bool
    explicit: bool


class PathIndex:
    """Track implicit parents and explicit entries without silent overwrites."""

    def __init__(self, max_paths: int | None = None) -> None:
        self._max_paths = max_paths
        self._paths: dict[str, _PathRecord] = {}

    def add(self, path: str, directory: bool) -> None:
        parts = path_parts(path)
        for index in range(1, len(parts) + 1):
            spelling = "/".join(parts[:index])
            explicit = index == len(parts)
            self._register(spelling, directory or not explicit, explicit)

    def _register(self, spelling: str, directory: bool, explicit: bool) -> None:
        key = windows_key(spelling)
        existing = self._paths.get(key)
        if existing:
            if existing.spelling != spelling:
                raise PackageError(f"Windows path collision: {existing.spelling!r} / {spelling!r}")
            if existing.directory != directory:
                raise PackageError(f"File/directory conflict: {spelling!r}")
            if explicit and existing.explicit:
                raise PackageError(f"duplicate archive entry: {spelling!r}")
        if existing is None and self._max_paths is not None and len(self._paths) >= self._max_paths:
            raise PackageError("Archive entry count exceeds limit (including implicit folders)")
        self._paths[key] = _PathRecord(
            spelling, directory, explicit or bool(existing and existing.explicit)
        )
