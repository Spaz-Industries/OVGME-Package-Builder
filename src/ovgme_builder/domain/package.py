"""OvGME package metadata and canonical archive manifest."""

from dataclasses import dataclass, field
from enum import StrEnum

from ovgme_builder.domain.paths import PackageError, PathIndex, path_parts, validate_component

VERSION_FILE = "VERSION.txt"
README_FILE = "README.txt"
DESCRIPTION_FILE = "description.txt"
_METADATA_NAMES = frozenset(
    name.casefold() for name in (VERSION_FILE, README_FILE, DESCRIPTION_FILE)
)


class TargetProfile(StrEnum):
    """Convenience presets only; none changes the archive layout."""

    GENERIC = "generic"
    SAVED_GAMES = "saved_games"
    INSTALLATION = "installation"
    MSFS_COMMUNITY = "msfs_community"

    @property
    def label(self) -> str:
        return {
            TargetProfile.GENERIC: "Generic / custom application",
            TargetProfile.SAVED_GAMES: "DCS Saved Games",
            TargetProfile.INSTALLATION: "DCS installation directory",
            TargetProfile.MSFS_COMMUNITY: "Microsoft Flight Simulator Community",
        }[self]


def validate_ascii_text(value: str, label: str) -> None:
    if not value.isascii() or any(
        ord(char) < 32 and char not in "\r\n\t" or ord(char) == 127 for char in value
    ):
        raise PackageError(f"{label} must be printable ASCII text (client encoding unverified)")


@dataclass(frozen=True)
class PackageMetadata:
    name: str
    target: TargetProfile
    version: str | None = None
    description: str | None = None
    author: str | None = None

    def __post_init__(self) -> None:
        validate_component(self.name)
        validate_component(f"{self.name}.zip")
        if self.name.casefold() in _METADATA_NAMES:
            raise PackageError("Mod name conflicts with reserved root metadata")
        if not isinstance(self.target, TargetProfile):
            raise PackageError("Select a valid destination profile")
        if self.version is not None:
            validate_ascii_text(self.version, "version")
            # Version files are human-readable labels, not a strict semver field.
            normalized = self.version.replace("\r\n", "\n").replace("\r", "\n")
            object.__setattr__(self, "version", normalized.strip(" \t\n") or None)
        for key, text in (("description", self.description), ("author", self.author)):
            if text is not None:
                validate_ascii_text(text, key)
        if self.author and any(char in self.author for char in "\r\n\t"):
            raise PackageError("Author must be a single line")

    @property
    def filename(self) -> str:
        return f"{self.name}.zip"

    def metadata_files(self) -> dict[str, bytes]:
        files: dict[str, bytes] = {}
        if self.version is not None:
            files[VERSION_FILE] = self.version.encode("ascii")
        description = self.description
        if self.author:
            description = f"Author: {self.author}" + (f"\n\n{description}" if description else "")
        if description is not None:
            files[README_FILE] = description.encode("ascii")
        return files


@dataclass(frozen=True)
class PayloadEntry:
    path: str
    directory: bool = False
    size: int = 0

    def __post_init__(self) -> None:
        path_parts(self.path)
        if self.size < 0 or (self.directory and self.size):
            raise PackageError(f"Invalid entry size: {self.path!r}")


@dataclass(frozen=True)
class PackagePlan:
    metadata: PackageMetadata
    entries: tuple[PayloadEntry, ...]
    archive_names: tuple[str, ...] = field(init=False)

    def __post_init__(self) -> None:
        index = PathIndex()
        if not any(not entry.directory for entry in self.entries):
            raise PackageError("Package payload must contain at least one file")
        entries = tuple(sorted(self.entries, key=lambda entry: entry.path))
        for entry in entries:
            index.add(entry.path, entry.directory)
            path_parts(f"{self.metadata.name}/{entry.path}")
        object.__setattr__(self, "entries", entries)
        names = (f"{self.metadata.name}/", *self.metadata.metadata_files())
        object.__setattr__(
            self,
            "archive_names",
            (
                *names,
                *(
                    f"{self.metadata.name}/{entry.path}" + ("/" if entry.directory else "")
                    for entry in entries
                ),
            ),
        )
