"""Immutable project revision views and current-to-selected comparison."""

from dataclasses import dataclass, field

from ovgme_builder.domain.comparison import ComparisonRow
from ovgme_builder.domain.project import Project
from ovgme_builder.domain.schemas import PackageSchema


@dataclass(frozen=True)
class RevisionHistory:
    current: Project
    revisions: tuple[Project, ...]
    has_more: bool
    schemas: dict[int, PackageSchema | None] = field(default_factory=dict)


@dataclass(frozen=True)
class RevisionComparison:
    current: Project
    selected: Project
    rows: tuple[ComparisonRow, ...]
