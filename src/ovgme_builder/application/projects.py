"""Project lifecycle use cases; SQLite and file adapters are injected ports."""

from collections.abc import Collection, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from logging import getLogger
from pathlib import Path
from typing import IO, Protocol
from uuid import UUID, uuid4

from ovgme_builder.application.packages import PackageService
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, PayloadEntry, TargetProfile
from ovgme_builder.domain.project import Project, RevisionConflict

_log = getLogger(__name__)


class ProjectRecords(Protocol):
    def list(self) -> tuple[Project, ...]: ...
    def get(self, project_id: UUID) -> Project: ...
    def insert(self, project: Project) -> None: ...
    def update(self, project: Project, expected_revision: int) -> None: ...
    def delete(self, project_id: UUID, expected_revision: int) -> None: ...


class ProjectRepository(Protocol):
    def transaction(self) -> AbstractContextManager[ProjectRecords]: ...


class ProjectStorage(Protocol):
    def allocate(self, payload_id: UUID) -> Path: ...
    def create(self, payload_id: UUID) -> None: ...
    def path(self, payload_id: UUID) -> Path: ...
    def entries(self, payload_id: UUID) -> tuple[PayloadEntry, ...]: ...
    def clone(self, source_id: UUID, destination_id: UUID) -> None: ...
    def add_file(self, payload_id: UUID, path: str, stream: IO[bytes], size: int) -> None: ...
    def external_output(self, output: Path) -> None: ...
    def recover(self, live_ids: Collection[UUID]) -> None: ...


class ProjectService:
    """Only committed database rows identify published snapshots."""

    def __init__(
        self, repository: ProjectRepository, storage: ProjectStorage, packages: PackageService
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._packages = packages

    def list(self) -> tuple[Project, ...]:
        with self._repository.transaction() as records:
            return records.list()

    def get(self, project_id: UUID) -> Project:
        with self._repository.transaction() as records:
            return records.get(project_id)

    def create(self, metadata: PackageMetadata) -> Project:
        with self._mutation() as records:
            project = _new_project(metadata, uuid4())
            self._storage.create(project.payload_id)
            records.insert(project)
            return project

    def update(self, project_id: UUID, revision: int, metadata: PackageMetadata) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            updated = _next_revision(current, metadata=metadata)
            records.update(updated, revision)
            return updated

    def duplicate(self, project_id: UUID, revision: int) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            duplicate = _new_project(current.metadata, uuid4())
            self._storage.clone(current.payload_id, duplicate.payload_id)
            records.insert(duplicate)
            return duplicate

    def delete(self, project_id: UUID, revision: int) -> None:
        with self._mutation() as records:
            _checked(records, project_id, revision)
            records.delete(project_id, revision)

    def add_file(
        self, project_id: UUID, revision: int, path: str, stream: IO[bytes], size: int
    ) -> Project:
        with self._mutation() as records:
            current = _checked(records, project_id, revision)
            updated = _next_revision(current, payload_id=uuid4())
            self._storage.clone(current.payload_id, updated.payload_id)
            self._storage.add_file(updated.payload_id, path, stream, size)
            records.update(updated, revision)
            return updated

    def entries(self, project_id: UUID) -> tuple[PayloadEntry, ...]:
        with self._repository.transaction() as records:
            return self._storage.entries(records.get(project_id).payload_id)

    def preview(self, project_id: UUID) -> PackagePlan:
        with self._repository.transaction() as records:
            project = records.get(project_id)
            return self._packages.preview(self._storage.path(project.payload_id), project.metadata)

    def export(self, project_id: UUID, revision: int, output: Path) -> Path:
        """Output must be an application-controlled directory, never a client path."""
        with self._repository.transaction() as records:
            project = _checked(records, project_id, revision)
            self._storage.external_output(output)
            return self._packages.export(
                self._storage.path(project.payload_id), project.metadata, output
            )

    def import_archive(self, archive: Path, target: TargetProfile) -> Project:
        """Archive is a staged, application-controlled upload."""
        with self._mutation() as records:
            payload_id = uuid4()
            plan = self._packages.import_archive(
                archive, target, self._storage.allocate(payload_id)
            )
            project = _new_project(plan.metadata, payload_id)
            records.insert(project)
            return project

    def recover(self) -> None:
        with self._repository.transaction() as records:
            self._storage.recover({project.payload_id for project in records.list()})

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


def _new_project(metadata: PackageMetadata, payload_id: UUID) -> Project:
    now = datetime.now(UTC)
    return Project(uuid4(), metadata, now, now, 1, payload_id)


def _checked(records: ProjectRecords, project_id: UUID, revision: int) -> Project:
    project = records.get(project_id)
    if type(revision) is not int or project.revision != revision:
        raise RevisionConflict("Project has changed; reload before editing")
    return project


def _next_revision(
    project: Project, *, metadata: PackageMetadata | None = None, payload_id: UUID | None = None
) -> Project:
    return replace(
        project,
        metadata=metadata if metadata is not None else project.metadata,
        payload_id=payload_id if payload_id is not None else project.payload_id,
        revision=project.revision + 1,
        updated_at=max(project.updated_at, datetime.now(UTC)),
    )
