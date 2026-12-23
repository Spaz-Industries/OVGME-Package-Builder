"""Immutable project revision views and current-to-selected comparison."""

from dataclasses import dataclass

from ovgme_builder.domain.comparison import ComparisonRow
from ovgme_builder.domain.project import Project


@dataclass(frozen=True)
class RevisionHistory:
    current: Project
    revisions: tuple[Project, ...]
    has_more: bool


@dataclass(frozen=True)
class RevisionComparison:
    current: Project
    selected: Project
    rows: tuple[ComparisonRow, ...]
