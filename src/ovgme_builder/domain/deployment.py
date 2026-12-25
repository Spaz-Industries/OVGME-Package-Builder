"""A deployment journal describes one immutable installation, not the editable project."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class DeploymentState(StrEnum):
    DEPLOYING = "deploying"
    DEPLOYED = "deployed"
    REMOVING = "removing"
    RECOVERY = "recovery_required"


@dataclass(frozen=True)
class InstalledFile:
    path: str
    installed_hash: str
    original_hash: str | None


@dataclass(frozen=True)
class Deployment:
    id: UUID
    project_id: UUID
    revision: int
    version: str | None
    root: str
    root_identity: tuple[int, int]
    started_at: datetime
    state: DeploymentState
    files: tuple[InstalledFile, ...]
    created_dirs: tuple[str, ...]


@dataclass(frozen=True)
class RemovalConflict:
    path: str
    missing: bool
    restores_original: bool


@dataclass(frozen=True)
class RemovalReview:
    deployment_id: UUID
    root: str
    conflicts: tuple[RemovalConflict, ...]
    token: str
