"""Persistent project identity, metadata and optimistic revision."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ovgme_builder.domain.package import PackageMetadata
from ovgme_builder.domain.paths import PackageError


class ProjectNotFound(PackageError):
    """The requested project no longer exists."""


class RevisionConflict(PackageError):
    """The caller must reload the project before editing it."""


@dataclass(frozen=True)
class Project:
    id: UUID
    metadata: PackageMetadata
    created_at: datetime
    updated_at: datetime
    revision: int
    payload_id: UUID
