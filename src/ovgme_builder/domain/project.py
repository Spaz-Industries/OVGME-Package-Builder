"""Persistent project identity, metadata and optimistic revision."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from ovgme_builder.domain.package import PackageMetadata
from ovgme_builder.domain.paths import PackageError


class ProjectNotFound(PackageError):
    """The requested project no longer exists."""


class RevisionConflict(PackageError):
    """The caller must reload the project before editing it."""


DESTINATION_NAME_LIMIT = 120
DESTINATION_ROOT_LIMIT = 1024


@dataclass(frozen=True)
class DestinationDetails:
    """Project-only reference text, never resolved as a filesystem path or archived."""

    name: str | None = None
    root: str | None = None

    def __post_init__(self) -> None:
        for value, label, limit in (
            (self.name, "Destination name", DESTINATION_NAME_LIMIT),
            (self.root, "Destination base directory", DESTINATION_ROOT_LIMIT),
        ):
            if value is not None and (not value.isprintable() or len(value) > limit):
                raise PackageError(f"{label} must be single-line text (maximum {limit} characters)")


@dataclass(frozen=True)
class Project:
    id: UUID
    metadata: PackageMetadata
    created_at: datetime
    updated_at: datetime
    revision: int
    payload_id: UUID
    destination: DestinationDetails = field(default_factory=DestinationDetails)

    @property
    def destination_label(self) -> str:
        return self.destination.name or self.metadata.target.label
