"""Declarative package layout definitions; never absolute deployment destinations."""

import re
from dataclasses import dataclass

from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError, path_parts

BUILTIN_ID_PREFIX = "builtin-"


class SchemaNotFound(PackageError):
    """The requested schema version does not exist."""


class SchemaConflict(PackageError):
    """A definition is stale, already exists, or is referenced."""


def validate_schema_key(schema_id: str, version: int) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", schema_id):
        raise PackageError("Schema ID must be 1–64 lowercase ASCII letters, digits or hyphens")
    if type(version) is not int or not 1 <= version <= 2**63 - 1:
        raise PackageError("Schema version must be a positive SQLite integer")


@dataclass(frozen=True)
class PackageSchema:
    id: str
    version: int
    label: str
    target: TargetProfile
    prefix: str

    def __post_init__(self) -> None:
        validate_schema_key(self.id, self.version)
        if not self.label.strip() or not self.label.isprintable() or len(self.label) > 120:
            raise PackageError("Schema label must be printable text (1–120 characters)")
        if not isinstance(self.target, TargetProfile):
            raise PackageError("Select a valid destination profile")
        if self.prefix:
            path_parts(self.prefix)

    @property
    def builtin(self) -> bool:
        return self.id.startswith(BUILTIN_ID_PREFIX)


def _dcs(
    key: str, label: str, prefix: str, target: TargetProfile = TargetProfile.SAVED_GAMES
) -> PackageSchema:
    return PackageSchema(f"{BUILTIN_ID_PREFIX}dcs-{key}", 1, f"DCS {label}", target, prefix)


# Retain old definitions when introducing new versions; never silently change their meaning.
BUILTIN_SCHEMAS = (
    PackageSchema("builtin-generic", 1, "Generic / unchanged", TargetProfile.GENERIC, ""),
    _dcs("aircraft", "Aircraft (Saved Games)", "Mods/aircraft"),
    _dcs("liveries", "Liveries (Saved Games)", "Liveries"),
    _dcs("missions", "Missions (Saved Games)", "Missions"),
    _dcs("scripts", "Scripts (Saved Games)", "Scripts"),
    _dcs(
        "terrain-module",
        "Terrain module (installation)",
        "Mods/terrains",
        TargetProfile.INSTALLATION,
    ),
)
