"""Read-only deployment review and installed-revision comparison models."""

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from ovgme_builder.domain.deployment import InstalledFile


class Change(StrEnum):
    ADD = "add"
    REPLACE = "replace"
    IDENTICAL = "identical"
    REMOVE = "remove"
    CHANGED = "changed"
    CREATE_FOLDER = "create_folder"
    EXISTING_FOLDER = "existing_folder"


class LiveState(StrEnum):
    MATCHES = "matches"
    MODIFIED = "modified"
    MISSING = "missing"
    UNSAFE = "unsafe"


@dataclass(frozen=True)
class ComparisonRow:
    path: str
    change: Change
    live: LiveState | None = None
    detail: str = ""


@dataclass(frozen=True)
class Comparison:
    root: str
    revision: int
    version: str | None
    rows: tuple[ComparisonRow, ...]
    blockers: tuple[str, ...] = ()
    token: str | None = None
    installed_revision: int | None = None
    installed_version: str | None = None
    destination_changed: bool = False


def review_token(
    project_id: UUID,
    revision: int,
    root: str,
    root_identity: tuple[int, int],
    files: tuple[InstalledFile, ...],
    created_dirs: tuple[str, ...],
) -> str:
    """Bind confirmation to the exact original and proposed bytes and destination."""
    data = (
        str(project_id),
        revision,
        root,
        root_identity,
        [(file.path, file.installed_hash, file.original_hash) for file in files],
        created_dirs,
    )
    return hashlib.sha256(json.dumps(data, ensure_ascii=True).encode("ascii")).hexdigest()
