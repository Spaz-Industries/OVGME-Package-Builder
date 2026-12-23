"""Reusable metadata and folder skeletons, independent of files and deployments."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError, PathIndex, path_parts
from ovgme_builder.domain.project import ProjectNotFound

TEMPLATE_LABEL_LIMIT = 120


class TemplateNotFound(ProjectNotFound):
    """A requested template was removed or never existed."""


@dataclass(frozen=True)
class PackageTemplate:
    id: UUID
    label: str
    metadata: PackageMetadata
    folders: tuple[str, ...]
    created_at: datetime

    def __post_init__(self) -> None:
        if (
            not self.label.strip()
            or not self.label.isprintable()
            or len(self.label) > TEMPLATE_LABEL_LIMIT
        ):
            raise PackageError(
                f"Template name must be printable text (1–{TEMPLATE_LABEL_LIMIT} characters)"
            )


@dataclass(frozen=True)
class TemplateSummary:
    id: UUID
    label: str
    name: str
    target: TargetProfile
    version: str | None
    folder_count: int
    created_at: datetime


@dataclass(frozen=True)
class TemplatePage:
    items: tuple[TemplateSummary, ...]
    has_more: bool


def expand_folders(paths: tuple[str, ...], limits: ArchiveLimits) -> tuple[str, ...]:
    """Normalize explicit folder input into a complete parent-first skeleton."""
    index = PathIndex(limits.max_entries)
    all_paths: set[str] = set()
    for path in paths:
        index.add(path, True)
        parts = path_parts(path)
        all_paths.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
    return tuple(sorted(all_paths))


def validate_skeleton(
    metadata: PackageMetadata, folders: tuple[str, ...], limits: ArchiveLimits
) -> None:
    """Validate the future archive layout without requiring a file in a draft."""
    index = PathIndex(limits.max_entries)
    known = set(folders)
    for folder in folders:
        parts = path_parts(folder)
        path_parts(f"{metadata.name}/{folder}")
        if len(parts) > 1 and "/".join(parts[:-1]) not in known:
            raise PackageError("Template folder skeleton must contain its parent directories")
        index.add(folder, True)
    files = metadata.metadata_files()
    limits.check_count(1 + len(files) + len(folders))
    for data in files.values():
        limits.check_entry(len(data), len(data), metadata=True)
    limits.check_total(sum(len(data) for data in files.values()))
