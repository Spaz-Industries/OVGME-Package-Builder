"""Project lifecycle use cases; SQLite and file adapters are injected ports."""

from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from logging import getLogger
from pathlib import Path
from typing import IO, Protocol
from uuid import UUID, uuid4

from ovgme_builder.application.packages import PackageService
from ovgme_builder.application.revisions import compare_payloads
from ovgme_builder.domain.comparison import Change, ComparisonRow
from ovgme_builder.domain.deployment_progress import NO_PROGRESS, DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.merge import MergePreview, map_entries, validate_mapping
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, PayloadEntry, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails, Project, RevisionConflict
from ovgme_builder.domain.repair import RepairPreview, plan_repair
from ovgme_builder.domain.revisions import RevisionComparison, RevisionHistory
from ovgme_builder.domain.schema_mapping import RootMapping, validate_canonical_layout
from ovgme_builder.domain.schemas import PackageSchema
from ovgme_builder.domain.templates import (
    PackageTemplate,
    TemplatePage,
    TemplateSummary,
    expand_folders,
    validate_skeleton,
)
from ovgme_builder.domain.upload import UploadFile

_log = getLogger(__name__)


class ProjectRecords(Protocol):
    def list(self) -> tuple[Project, ...]: ...
    def get(self, project_id: UUID) -> Project: ...
    def revisions(self, project_id: UUID, offset: int, limit: int) -> tuple[Project, ...]: ...
    def revision(self, project_id: UUID, revision: int) -> Project: ...
    def list_templates(self, offset: int, limit: int) -> tuple[TemplateSummary, ...]: ...
    def template(self, template_id: UUID) -> PackageTemplate: ...
    def insert_template(self, template: PackageTemplate) -> None: ...
    def delete_template(self, template_id: UUID) -> None: ...
    def live_payload_ids(self) -> set[UUID]: ...
    def insert(self, project: Project) -> None: ...
    def schema_for(self, project: Project) -> PackageSchema | None: ...
    def inherit_schema(self, source: Project, destination: Project) -> None: ...
    def has_deployment(self, project_id: UUID) -> bool: ...
    def record_schema(
        self, project: Project, schema: PackageSchema, provenance: dict[str, object]
    ) -> None: ...
    def update(self, project: Project, expected_revision: int) -> None: ...
    def delete(self, project_id: UUID, expected_revision: int) -> None: ...


class ProjectRepository(Protocol):
    def transaction(self) -> AbstractContextManager[ProjectRecords]: ...


class ProjectStorage(Protocol):
    def allocate(self, payload_id: UUID) -> Path: ...
    def create(self, payload_id: UUID) -> None: ...
    def path(self, payload_id: UUID) -> Path: ...
    def entries(self, payload_id: UUID) -> tuple[PayloadEntry, ...]: ...
    def digest(
        self, payload_id: UUID, entry: PayloadEntry, progress: DeploymentProgress = NO_PROGRESS
    ) -> str: ...
    def clone(self, source_id: UUID, destination_id: UUID) -> None: ...
    def add_files(
        self, payload_id: UUID, uploads: Sequence[UploadFile], folders: Sequence[str]
    ) -> None: ...
    def write_merge(
        self,
        source_id: UUID,
        destination_id: UUID,
        staged: Path,
        selected: dict[str, tuple[PayloadEntry, bool]],
        progress: DeploymentProgress,
    ) -> None: ...
    def write_repair(
        self,
        destination_id: UUID,
        staged: Path,
        selected: dict[str, PayloadEntry],
        progress: DeploymentProgress,
    ) -> None: ...
    def rename_entry(self, payload_id: UUID, path: str, new_name: str) -> None: ...
    def delete_entry(self, payload_id: UUID, path: str) -> None: ...
    def external_output(self, output: Path) -> None: ...
    def recover(self, live_ids: Collection[UUID]) -> None: ...


@dataclass(frozen=True)
class ProjectView:
    project: Project
    entries: tuple[PayloadEntry, ...]
    plan: PackagePlan | None
    validation_error: str | None
    schema: PackageSchema | None = None


class ProjectService:
    """Only committed database rows identify published snapshots."""

    def __init__(
        self,
        repository: ProjectRepository,
        storage: ProjectStorage,
        packages: PackageService,
        limits: ArchiveLimits | None = None,
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._packages = packages
        self._limits = limits or ArchiveLimits()

    def list(self) -> tuple[Project, ...]:
        with self._repository.transaction() as records:
            return records.list()

    def get(self, project_id: UUID) -> Project:
        with self._repository.transaction() as records:
            return records.get(project_id)

    def schema(self, project_id: UUID) -> PackageSchema | None:
        with self._repository.transaction() as records:
            return records.schema_for(records.get(project_id))

    def _validate_bound(self, records: ProjectRecords, source: Project, snapshot: Project) -> None:
        schema = records.schema_for(source)
        if schema is not None:
            validate_canonical_layout(
                snapshot.metadata, schema, self._storage.entries(snapshot.payload_id)
            )

    def create(
        self, metadata: PackageMetadata, *, destination: DestinationDetails | None = None
    ) -> Project:
        with self._mutation() as records:
            project = _new_project(metadata, uuid4(), destination)
            self._storage.create(project.payload_id)
            records.insert(project)
            return project

    def templates(self, offset: int = 0) -> TemplatePage:
        if not 0 <= offset <= 1_000_000:
            raise PackageError("Invalid template page")
        with self._repository.transaction() as records:
            items = records.list_templates(offset, 51)
            return TemplatePage(items[:50], len(items) > 50)

    def template(self, template_id: UUID) -> PackageTemplate:
        with self._repository.transaction() as records:
            return records.template(template_id)

    def template_source(self, project_id: UUID, revision: int) -> tuple[Project, tuple[str, ...]]:
        with self._repository.transaction() as records:
            source = records.revision(project_id, revision)
            return source, self._template_folders(source)

    def _template_folders(self, source: Project) -> tuple[str, ...]:
        return tuple(
            entry.path for entry in self._storage.entries(source.payload_id) if entry.directory
        )

    def save_template(
        self, project_id: UUID, revision: int, label: str, *, include_folders: bool
    ) -> PackageTemplate:
        with self._repository.transaction() as records:
            source = records.revision(project_id, revision)
            folders = self._template_folders(source) if include_folders else ()
            return self._insert_template(records, label, source.metadata, folders)

    def _insert_template(
        self,
        records: ProjectRecords,
        label: str,
        metadata: PackageMetadata,
        folders: tuple[str, ...],
    ) -> PackageTemplate:
        validate_skeleton(metadata, folders, self._limits)
        template = PackageTemplate(uuid4(), label.strip(), metadata, folders, datetime.now(UTC))
        records.insert_template(template)
        return template

    def create_template(
        self, label: str, metadata: PackageMetadata, folders: tuple[str, ...]
    ) -> PackageTemplate:
        with self._repository.transaction() as records:
            return self._insert_template(
                records, label, metadata, expand_folders(folders, self._limits)
            )

    def instantiate_template(
        self,
        template_id: UUID,
        metadata: PackageMetadata,
        *,
        destination: DestinationDetails | None = None,
    ) -> Project:
        with self._mutation() as records:
            template = records.template(template_id)
            validate_skeleton(metadata, template.folders, self._limits)
            project = _new_project(metadata, uuid4(), destination)
            self._storage.create(project.payload_id)
            self._storage.add_files(project.payload_id, (), template.folders)
            records.insert(project)
            return project

    def delete_template(self, template_id: UUID) -> None:
        with self._repository.transaction() as records:
            records.delete_template(template_id)

    def update(
        self,
        project_id: UUID,
        revision: int,
        metadata: PackageMetadata,
        *,
        destination: DestinationDetails | None = None,
    ) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            updated = _next_revision(current, metadata=metadata, destination=destination)
            self._validate_bound(records, current, updated)
            _publish_inherited(records, current, updated, revision)
            return updated

    def history(self, project_id: UUID, offset: int = 0) -> RevisionHistory:
        if not 0 <= offset <= 1_000_000:
            raise PackageError("Invalid history page")
        with self._repository.transaction() as records:
            current = records.get(project_id)
            revisions = records.revisions(project_id, offset, 51)
            return RevisionHistory(
                current,
                revisions[:50],
                len(revisions) > 50,
                {item.revision: records.schema_for(item) for item in revisions[:50]},
            )

    def compare_revision(self, project_id: UUID, revision: int) -> RevisionComparison:
        with self._repository.transaction() as records:
            current = records.get(project_id)
            selected = records.revision(project_id, revision)
            current_entries = self._storage.entries(current.payload_id)
            if current.payload_id == selected.payload_id:
                rows = tuple(
                    ComparisonRow(entry.path, Change.IDENTICAL) for entry in current_entries
                )
                return RevisionComparison(current, selected, rows)
            rows = compare_payloads(
                current_entries,
                self._storage.entries(selected.payload_id),
                lambda entry: self._storage.digest(current.payload_id, entry),
                lambda entry: self._storage.digest(selected.payload_id, entry),
            )
            return RevisionComparison(current, selected, rows)

    def map_update(
        self,
        project_id: UUID,
        revision: int,
        entries: tuple[PayloadEntry, ...],
        source: str,
        destination: str,
    ) -> dict[str, PayloadEntry]:
        """Use the same normalization planner for schema-bound ZIP/folder updates."""
        with self._repository.transaction() as records:
            project = _checked(records, project_id, revision)
            schema = records.schema_for(project)
            if schema is None:
                return map_entries(entries, source, destination)
            rules = (RootMapping("", destination),) if destination else ()
            preview = plan_repair(
                entries,
                source,
                (),
                project.metadata,
                self._limits,
                project.destination,
                schema=schema,
                rules=rules,
                allow_draft=True,
            )
            if not preview.draft and preview.plan is None:
                assert preview.layout is not None
                raise PackageError("; ".join(preview.layout.errors))
            return preview.selected

    def merge_preview(
        self,
        project_id: UUID,
        revision: int,
        incoming: dict[str, PayloadEntry],
        digest: Callable[[PayloadEntry], str],
        max_entries: int,
        progress: DeploymentProgress = NO_PROGRESS,
    ) -> MergePreview:

        with self._repository.transaction() as records:
            current = _checked(records, project_id, revision)
            entries = self._storage.entries(current.payload_id)
            validate_mapping(entries, incoming, max_entries)
            mapped = tuple(replace(entry, path=path) for path, entry in incoming.items())
            schema = records.schema_for(current)
            validate_canonical_layout(current.metadata, schema, entries)
            validate_canonical_layout(current.metadata, schema, mapped)
            rows = compare_payloads(
                entries,
                mapped,
                lambda entry: self._storage.digest(current.payload_id, entry, progress),
                lambda entry: digest(incoming[entry.path]),
            )
            return MergePreview(entries, incoming, rows)

    def merge_update(
        self,
        project_id: UUID,
        revision: int,
        staged: Path,
        selected: dict[str, tuple[PayloadEntry, bool]],
        version: str,
        progress: DeploymentProgress,
    ) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            metadata = replace(current.metadata, version=version or None)
            updated = _next_revision(current, metadata=metadata, payload_id=uuid4())
            self._storage.write_merge(
                current.payload_id, updated.payload_id, staged, selected, progress
            )
            plan = self._packages.preview(self._storage.path(updated.payload_id), metadata)
            validate_canonical_layout(metadata, records.schema_for(current), plan.entries)
            progress.commit()
            _publish_inherited(records, current, updated, revision)
            return updated

    def repair_package(
        self,
        staged: Path,
        preview: RepairPreview,
        progress: DeploymentProgress,
        *,
        destination: DestinationDetails | None = None,
    ) -> Project:
        """Publish a new validated project in one transaction; never modify an existing one."""
        plan = preview.require_plan()
        with self._mutation() as records:
            project = _new_project(plan.metadata, uuid4(), destination)
            self._storage.write_repair(project.payload_id, staged, preview.selected, progress)
            actual = self._packages.preview(
                self._storage.path(project.payload_id), project.metadata
            )
            if actual != plan:
                raise PackageError("Repaired payload differs from the confirmed preview")
            progress.commit()
            records.insert(project)
            if preview.layout is not None and preview.layout.schema is not None:
                records.record_schema(project, preview.layout.schema, preview.provenance())
            return project

    def _layout_review(
        self,
        records: ProjectRecords,
        project: Project,
        schema: PackageSchema,
        rules: tuple[RootMapping, ...],
    ) -> RepairPreview:
        if records.has_deployment(project.id):
            raise PackageError("Remove the existing deployment before changing the layout schema")
        entries = self._storage.entries(project.payload_id)
        preview = plan_repair(
            entries,
            "",
            (),
            project.metadata,
            self._limits,
            project.destination,
            schema=schema,
            rules=rules,
            allow_draft=True,
        )
        if preview.plan is None:
            return preview
        digest = sha256()
        for entry in entries:
            if not entry.directory:
                digest.update(self._storage.digest(project.payload_id, entry).encode("ascii"))
        return replace(preview, payload_digest=digest.hexdigest())

    def layout_preview(
        self,
        project_id: UUID,
        revision: int,
        schema: PackageSchema,
        rules: tuple[RootMapping, ...],
    ) -> tuple[Project, RepairPreview]:
        with self._repository.transaction() as records:
            project = _checked(records, project_id, revision)
            return project, self._layout_review(records, project, schema, rules)

    def apply_layout(
        self,
        project_id: UUID,
        revision: int,
        schema: PackageSchema,
        rules: tuple[RootMapping, ...],
        expected_review: str,
    ) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            preview = self._layout_review(records, current, schema, rules)
            if layout_review_key(current, preview) != expected_review:
                raise RevisionConflict("Layout or source changed; review the package again")
            if not preview.draft:
                preview.require_plan()
            updated = _next_revision(current)
            expected_entries = tuple(
                PayloadEntry(path, entry.directory, entry.size)
                for path, entry in sorted(preview.selected.items())
            )
            if expected_entries != self._storage.entries(current.payload_id):
                updated = replace(updated, payload_id=uuid4())
                self._storage.write_repair(
                    updated.payload_id,
                    self._storage.path(current.payload_id),
                    preview.selected,
                    NO_PROGRESS,
                )
            actual_entries = self._storage.entries(updated.payload_id)
            if actual_entries != expected_entries:
                raise PackageError("Repaired payload differs from the confirmed preview")
            validate_canonical_layout(updated.metadata, schema, actual_entries)
            if not preview.draft:
                actual = self._packages.preview(
                    self._storage.path(updated.payload_id), updated.metadata
                )
                if actual != preview.plan:
                    raise PackageError("Repaired payload differs from the confirmed preview")
            records.update(updated, revision)
            records.record_schema(
                updated,
                schema,
                {
                    **preview.provenance(),
                    "source_project": current.id.hex,
                    "source_revision": revision,
                },
            )
            return updated

    def restore_revision(self, project_id: UUID, revision: int, selected: int) -> Project:
        """Publish a new revision referencing the retained payload; never deploy it."""
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            previous = records.revision(project_id, selected)
            if previous.revision == current.revision:
                raise PackageError("Choose a previous revision to restore")
            # Recheck safety and limits before publishing, including empty drafts.
            self._storage.entries(previous.payload_id)
            restored = _next_revision(
                current, metadata=previous.metadata, payload_id=previous.payload_id
            )
            self._validate_bound(records, previous, restored)
            _publish_inherited(records, previous, restored, revision)
            return restored

    def duplicate(self, project_id: UUID, revision: int) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            duplicate = _new_project(current.metadata, uuid4(), current.destination)
            self._validate_bound(records, current, current)
            self._storage.clone(current.payload_id, duplicate.payload_id)
            records.insert(duplicate)
            records.inherit_schema(current, duplicate)
            return duplicate

    def delete(self, project_id: UUID, revision: int) -> None:
        with self._mutation() as records:
            _checked(records, project_id, revision)
            records.delete(project_id, revision)

    def add_file(
        self, project_id: UUID, revision: int, path: str, stream: IO[bytes], size: int
    ) -> Project:
        return self.add_files(project_id, revision, (UploadFile(path, stream, size),))

    def add_files(
        self,
        project_id: UUID,
        revision: int,
        uploads: Sequence[UploadFile],
        folders: Sequence[str] = (),
    ) -> Project:
        if not uploads and not folders:
            raise PackageError("Select at least one file or folder")
        return self._edit_payload(
            project_id,
            revision,
            lambda payload_id: self._storage.add_files(payload_id, uploads, folders),
        )

    def create_folder(self, project_id: UUID, revision: int, path: str) -> Project:
        return self.add_files(project_id, revision, (), (path,))

    def rename_entry(self, project_id: UUID, revision: int, path: str, new_name: str) -> Project:
        return self._edit_payload(
            project_id,
            revision,
            lambda payload_id: self._storage.rename_entry(payload_id, path, new_name),
        )

    def delete_entry(self, project_id: UUID, revision: int, path: str) -> Project:
        return self._edit_payload(
            project_id, revision, lambda payload_id: self._storage.delete_entry(payload_id, path)
        )

    def _edit_payload(
        self, project_id: UUID, revision: int, edit: Callable[[UUID], None]
    ) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            updated = _next_revision(current, payload_id=uuid4())
            self._storage.clone(current.payload_id, updated.payload_id)
            edit(updated.payload_id)
            self._validate_bound(records, current, updated)
            _publish_inherited(records, current, updated, revision)
            return updated

    def view(self, project_id: UUID) -> ProjectView:
        """Read metadata, workspace and validation from one committed snapshot."""
        with self._repository.transaction() as records:
            project = records.get(project_id)
            entries = self._storage.entries(project.payload_id)
            schema = records.schema_for(project)
            try:
                validate_canonical_layout(project.metadata, schema, entries)
                plan = self._packages.preview(
                    self._storage.path(project.payload_id), project.metadata
                )
            except PackageError as error:
                return ProjectView(project, entries, None, str(error), schema)
            return ProjectView(project, entries, plan, None, schema)

    def entries(self, project_id: UUID) -> tuple[PayloadEntry, ...]:
        with self._repository.transaction() as records:
            return self._storage.entries(records.get(project_id).payload_id)

    def preview(self, project_id: UUID) -> PackagePlan:
        with self._repository.transaction() as records:
            project = records.get(project_id)
            plan = self._packages.preview(self._storage.path(project.payload_id), project.metadata)
            validate_canonical_layout(project.metadata, records.schema_for(project), plan.entries)
            return plan

    def export(self, project_id: UUID, revision: int, output: Path) -> Path:
        """Output must be an application-controlled directory, never a client path."""
        with self._repository.transaction() as records:
            project = _checked(records, project_id, revision)
            self._validate_bound(records, project, project)
            self._storage.external_output(output)
            return self._packages.export(
                self._storage.path(project.payload_id), project.metadata, output
            )

    def import_archive(
        self, archive: Path, target: TargetProfile, *, destination: DestinationDetails | None = None
    ) -> Project:
        """Archive is a staged, application-controlled upload."""
        with self._mutation() as records:
            payload_id = uuid4()
            plan = self._packages.import_archive(
                archive, target, self._storage.allocate(payload_id)
            )
            project = _new_project(plan.metadata, payload_id, destination)
            records.insert(project)
            return project

    def recover(self) -> None:
        with self._repository.transaction() as records:
            self._storage.recover(records.live_payload_ids())

    @contextmanager
    def _mutation(self) -> Iterator[ProjectRecords]:
        try:
            with self._repository.transaction() as records:
                yield records
        finally:
            # Check committed rows under a new transaction before deleting anything.
            # A cleanup failure must not disguise a successful commit or failed mutation.
            try:
                self.recover()
            except Exception as error:
                _log.warning("Project snapshot cleanup deferred (%s)", type(error).__name__)


def _new_project(
    metadata: PackageMetadata, payload_id: UUID, destination: DestinationDetails | None
) -> Project:
    now = datetime.now(UTC)
    return Project(uuid4(), metadata, now, now, 1, payload_id, destination or DestinationDetails())


def _checked(records: ProjectRecords, project_id: UUID, revision: int) -> Project:
    project = records.get(project_id)
    if type(revision) is not int or project.revision != revision:
        raise RevisionConflict("Project has changed; reload before editing")
    return project


def _next_revision(
    project: Project,
    *,
    metadata: PackageMetadata | None = None,
    payload_id: UUID | None = None,
    destination: DestinationDetails | None = None,
) -> Project:
    return replace(
        project,
        metadata=metadata if metadata is not None else project.metadata,
        payload_id=payload_id if payload_id is not None else project.payload_id,
        destination=destination if destination is not None else project.destination,
        revision=project.revision + 1,
        updated_at=max(project.updated_at, datetime.now(UTC)),
    )


def layout_review_key(project: Project, preview: RepairPreview) -> str:
    """Bind confirmation to the immutable source revision and its exact mapping."""
    return sha256(repr((project, preview)).encode("utf-8")).hexdigest()


def _publish_inherited(
    records: ProjectRecords, source: Project, updated: Project, revision: int
) -> None:
    records.update(updated, revision)
    records.inherit_schema(source, updated)
