"""Local deployment use cases with committed journals and retryable restoration."""

from logging import getLogger
from pathlib import Path
from uuid import UUID

from ovgme_builder.application.projects import ProjectStorage
from ovgme_builder.application.workspace import (
    ARCHIVE_DIRECTORY,
    WorkspaceRecords,
    WorkspaceRepository,
)
from ovgme_builder.domain.deployment import Deployment, DeploymentState
from ovgme_builder.domain.deployment_progress import (
    NO_PROGRESS,
    DeploymentCancelled,
    DeploymentProgress,
)
from ovgme_builder.domain.package import PackagePlan
from ovgme_builder.domain.paths import PackageError, windows_key
from ovgme_builder.domain.project import RevisionConflict
from ovgme_builder.infrastructure.deployment_files import DeploymentFiles, RemovalChanges
from ovgme_builder.infrastructure.local_paths import directory, key, overlaps, separate

_log = getLogger(__name__)


def _find(records: WorkspaceRecords, project_id: UUID) -> Deployment | None:
    return next(
        (item for item in records.list_deployments() if item.project_id == project_id), None
    )


def _exact(records: WorkspaceRecords, project_id: UUID, identity: UUID) -> Deployment:
    item = _find(records, project_id)
    if item is None or item.id != identity:
        raise RevisionConflict("Deployment changed; reload the dashboard.")
    return item


def _check_conflicts(root: Path, plan: PackagePlan, active: tuple[Deployment, ...]) -> None:
    entries = {windows_key(entry.path) for entry in plan.entries}
    files = {windows_key(entry.path) for entry in plan.entries if not entry.directory}
    for item in active:
        other = Path(item.root)
        if not overlaps(root, other):
            continue
        if key(root) != key(other):
            raise PackageError("Nested deployment destinations are not supported.")
        if item.state != DeploymentState.DEPLOYED:
            raise PackageError("Finish recovering the interrupted deployment first.")
        for owned in item.files:
            owned_key = windows_key(owned.path)
            parts = owned_key.split("/")
            if owned_key in entries or any(
                "/".join(parts[:index]) in files for index in range(1, len(parts))
            ):
                raise PackageError(f"File conflicts with an active deployment: {owned.path}")


class DeploymentService:
    def __init__(
        self,
        repository: WorkspaceRepository,
        storage: ProjectStorage,
        files: DeploymentFiles,
        private: Path,
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._files = files
        self._private = private

    def list(self) -> dict[UUID, Deployment]:
        with self._repository.transaction() as records:
            return {item.project_id: item for item in records.list_deployments()}

    def deploy(
        self,
        project_id: UUID,
        revision: int,
        progress: DeploymentProgress = NO_PROGRESS,
    ) -> None:
        item = self._prepare(project_id, revision, progress)
        failure = self._apply(item, progress)
        if failure is not None:
            raise PackageError(failure)

    def _prepare(
        self,
        project_id: UUID,
        revision: int,
        progress: DeploymentProgress,
    ) -> Deployment:
        item = None
        progress.phase("Checking destination and project files")
        progress.checkpoint()
        try:
            with self._repository.transaction() as records:
                project = records.get(project_id)
                if project.revision != revision:
                    raise RevisionConflict("Project has changed; reload before deploying.")
                if _find(records, project_id) is not None:
                    raise PackageError("Remove the existing deployment first.")
                root = directory(project.destination.root or "")
                separate(root, self._private)
                library = records.setting(ARCHIVE_DIRECTORY)
                if library:
                    separate(root, Path(library))
                plan = PackagePlan(project.metadata, self._storage.entries(project.payload_id))
                _check_conflicts(root, plan, records.list_deployments())
                item = self._files.prepare(
                    project,
                    root,
                    self._storage.path(project.payload_id),
                    plan.entries,
                    progress,
                )
                progress.checkpoint()
                records.add_deployment(item)
            return item
        except BaseException:
            if item is not None:
                self._cleanup(item)
            raise

    def _apply(self, prepared: Deployment, progress: DeploymentProgress) -> str | None:
        cleanup = False
        cancelled = False
        failure = None
        with self._repository.transaction() as records:
            item = _exact(records, prepared.project_id, prepared.id)
            if item.state != DeploymentState.DEPLOYING:
                raise RevisionConflict("Deployment state changed; reload the dashboard.")
            try:
                progress.checkpoint()
                self._files.apply(item, progress)
                progress.commit()
            except (PackageError, OSError) as error:
                cancelled = isinstance(error, DeploymentCancelled)
                failure = "Deployment cancelled." if cancelled else f"Deployment failed: {error}"
                progress.rollback()
                try:
                    self._files.restore(item)
                except (PackageError, OSError):
                    records.deployment_state(item, DeploymentState.RECOVERY)
                    failure += " Recovery required; backups retained. Use Remove to retry."
                else:
                    records.delete_deployment(item)
                    cleanup = True
                    failure += " Original files restored."
            else:
                records.deployment_state(item, DeploymentState.DEPLOYED)
        if cleanup:
            self._cleanup(item)
            if cancelled:
                raise DeploymentCancelled(failure or "Deployment cancelled.")
        return failure

    def remove(
        self, project_id: UUID, identity: UUID, progress: DeploymentProgress = NO_PROGRESS
    ) -> None:
        progress.checkpoint()
        with self._repository.transaction() as records:
            item = _exact(records, project_id, identity)
            self._files.verify_restore(item, progress)
            progress.checkpoint()
            previous_state = item.state
            records.deployment_state(item, DeploymentState.REMOVING)
        self._restore(project_id, identity, previous_state, progress)

    def _restore(
        self,
        project_id: UUID,
        identity: UUID,
        previous_state: DeploymentState,
        progress: DeploymentProgress,
    ) -> None:
        failure = None
        cancelled = False
        changes = RemovalChanges()
        with self._repository.transaction() as records:
            item = _exact(records, project_id, identity)
            try:
                progress.checkpoint()
                self._files.restore(item, progress, changes)
                progress.commit()
            except DeploymentCancelled:
                progress.rollback()
                try:
                    self._files.undo_removal(item, changes)
                except (PackageError, OSError):
                    records.deployment_state(item, DeploymentState.RECOVERY)
                    failure = (
                        "Removal cancelled. Recovery required; backups retained. "
                        "Use Remove to retry."
                    )
                else:
                    state = (
                        DeploymentState.DEPLOYED
                        if previous_state == DeploymentState.DEPLOYED
                        else DeploymentState.RECOVERY
                    )
                    records.deployment_state(item, state)
                    failure = "Removal cancelled. Previous file state restored."
                    if state == DeploymentState.RECOVERY:
                        failure += " Recovery still required; use Remove to retry."
                    cancelled = True
            except (PackageError, OSError) as error:
                records.deployment_state(item, DeploymentState.RECOVERY)
                failure = f"Removal interrupted: {error}. Backups retained; retry Remove."
            else:
                records.delete_deployment(item)
        if cancelled:
            raise DeploymentCancelled(failure or "Removal cancelled.")
        if failure is not None:
            raise PackageError(failure)
        self._cleanup(item)

    def _cleanup(self, item: Deployment) -> None:
        try:
            self._files.discard(item.id)
        except (PackageError, OSError):
            _log.warning("Deployment backup cleanup deferred for %s", item.id)
