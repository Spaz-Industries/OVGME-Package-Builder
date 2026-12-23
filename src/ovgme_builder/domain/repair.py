"""Explicit recovery mapping. Never invent an installable root or delete source entries."""

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import PurePosixPath

from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.merge import map_entries
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, PayloadEntry
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails


@dataclass(frozen=True)
class RepairDiagnosis:
    filename: str
    canonical: PackageMetadata | None
    problem: str | None


@dataclass(frozen=True)
class RepairPreview:
    plan: PackagePlan
    source: str
    selected: dict[str, PayloadEntry]
    ignored: tuple[PayloadEntry, ...]
    destination: DestinationDetails
    excluded: frozenset[str]


def metadata_candidates(entries: tuple[PayloadEntry, ...]) -> tuple[PayloadEntry, ...]:
    """Only root text files can be explicitly excluded as external documentation."""
    return tuple(
        entry
        for entry in entries
        if not entry.directory
        and "/" not in entry.path
        and PurePosixPath(entry.path).suffix.casefold() == ".txt"
    )


def plan_repair(
    entries: tuple[PayloadEntry, ...],
    source: str,
    excluded: Collection[str],
    metadata: PackageMetadata,
    limits: ArchiveLimits,
    destination: DestinationDetails,
) -> RepairPreview:
    if not set(excluded) <= {entry.path for entry in metadata_candidates(entries)}:
        raise PackageError("Only listed root text files may be excluded")
    mapped = map_entries(entries, source, "")
    selected = {path: entry for path, entry in mapped.items() if entry.path not in excluded}
    plan = PackagePlan(
        metadata,
        tuple(PayloadEntry(path, entry.directory, entry.size) for path, entry in selected.items()),
    )
    limits.check_plan(plan)
    included = {entry.path for entry in selected.values()}
    ignored = tuple(
        entry for entry in entries if entry.path not in included and entry.path != source
    )
    return RepairPreview(plan, source, selected, ignored, destination, frozenset(excluded))
