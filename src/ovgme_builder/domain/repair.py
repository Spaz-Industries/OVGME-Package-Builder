"""Explicit recovery mapping. Never invent an installable root or delete source entries."""

from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.merge import map_entries
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, PayloadEntry
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails
from ovgme_builder.domain.schema_mapping import LayoutPlan, RootMapping, plan_layout
from ovgme_builder.domain.schemas import PackageSchema
from ovgme_builder.domain.templates import expand_folders, validate_skeleton


@dataclass(frozen=True)
class RepairDiagnosis:
    filename: str
    canonical: PackageMetadata | None
    problem: str | None
    archive_sha256: str = ""


@dataclass(frozen=True)
class RepairPreview:
    plan: PackagePlan | None
    source: str
    selected: dict[str, PayloadEntry]
    ignored: tuple[PayloadEntry, ...]
    destination: DestinationDetails
    excluded: frozenset[str]
    metadata: PackageMetadata
    layout: LayoutPlan | None = None
    rules: tuple[RootMapping, ...] = ()
    filename: str = ""
    source_digest: str = ""
    payload_digest: str = ""
    draft: bool = False

    def require_plan(self) -> PackagePlan:
        if self.plan is None:
            raise PackageError("Resolve schema mapping issues before creating the project")
        return self.plan

    def provenance(self) -> dict[str, object]:
        return {
            "filename": self.filename,
            "archive_sha256": self.source_digest,
            "source_root": self.source,
            "excluded": sorted(self.excluded),
            "ignored": [entry.path for entry in self.ignored],
            "rules": [
                {"source": rule.source, "destination": rule.destination} for rule in self.rules
            ],
            "payload_sha256": self.payload_digest,
            "mapping": [
                {
                    "source": f"{self.source}/{row.source.path}"
                    if self.source
                    else row.source.path,
                    "destination": row.destination.path if row.destination else None,
                    "status": row.status.value,
                    "directory": row.source.directory,
                }
                for row in self.layout.mappings
            ]
            if self.layout
            else [],
        }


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
    *,
    schema: PackageSchema | None = None,
    rules: tuple[RootMapping, ...] = (),
    filename: str = "",
    source_digest: str = "",
    allow_draft: bool = False,
) -> RepairPreview:
    if not set(excluded) <= {entry.path for entry in metadata_candidates(entries)}:
        raise PackageError("Only listed root text files may be excluded")
    mapped = {} if allow_draft and not entries and not source else map_entries(entries, source, "")
    selected = {path: entry for path, entry in mapped.items() if entry.path not in excluded}
    included = {entry.path for entry in selected.values()}
    ignored = tuple(
        entry for entry in entries if entry.path not in included and entry.path != source
    )
    layout = None
    if schema is not None:
        layout = plan_layout(
            metadata,
            schema,
            (replace(entry, path=path) for path, entry in selected.items()),
            rules=rules,
            allow_draft=allow_draft,
        )
        selected = _mapped_selection(layout, selected, limits) if layout.ready else {}
    elif rules:
        raise PackageError("Choose a schema before specifying layout rules")
    plan = None
    draft = layout is not None and layout.draft
    if draft:
        validate_skeleton(metadata, tuple(sorted(selected)), limits)
    elif layout is None or layout.ready:
        plan = PackagePlan(
            metadata,
            tuple(
                PayloadEntry(path, entry.directory, entry.size) for path, entry in selected.items()
            ),
        )
        limits.check_plan(plan)
    return RepairPreview(
        plan,
        source,
        selected,
        ignored,
        destination,
        frozenset(excluded),
        metadata,
        layout,
        rules,
        filename,
        source_digest,
        draft=draft,
    )


def _mapped_selection(
    layout: LayoutPlan, originals: dict[str, PayloadEntry], limits: ArchiveLimits
) -> dict[str, PayloadEntry]:
    """Materialize implicit parents to match the filesystem snapshot/export manifest."""
    selected = {
        row.destination.path: originals[row.source.path]
        for row in layout.mappings
        if row.destination is not None
    }
    folders = {
        path if entry.directory else path.rpartition("/")[0] for path, entry in selected.items()
    } - {""}
    for folder in expand_folders(tuple(sorted(folders)), limits):
        selected.setdefault(folder, PayloadEntry(folder, True))
    return selected
