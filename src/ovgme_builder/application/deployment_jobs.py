"""Bounded, in-process deployment jobs for the interactive local workspace."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from logging import getLogger
from pathlib import Path
from threading import Lock, Thread
from uuid import UUID, uuid4

from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.domain.deployment_progress import DeploymentCancelled, DeploymentProgress
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import ProjectNotFound, RevisionConflict

_log = getLogger(__name__)
MAX_JOBS = 32


class JobOperation(StrEnum):
    DEPLOY = "deploy"
    REMOVE = "remove"

    @property
    def label(self) -> str:
        return "Deployment" if self is JobOperation.DEPLOY else "Removal"

    @property
    def rollback_phase(self) -> str:
        return (
            "Restoring original files"
            if self is JobOperation.DEPLOY
            else "Restoring previous mod state"
        )

    @property
    def success_message(self) -> str:
        return (
            "Mod deployed. Original files are backed up."
            if self is JobOperation.DEPLOY
            else "Mod removed and original files restored."
        )


@dataclass(frozen=True)
class JobSnapshot:
    id: UUID
    project_id: UUID
    operation: JobOperation = JobOperation.DEPLOY
    state: str = "running"
    phase: str = "Preparing deployment"
    completed: int = 0
    total: int | None = None
    unit: str = "bytes"
    current_file: str = ""
    can_cancel: bool = True
    cancel_requested: bool = False
    message: str = ""
    recovery_path: str = ""


class JobControl(DeploymentProgress):
    """Synchronize observer updates and cancellation against the commit boundary."""

    def __init__(self, project_id: UUID, operation: JobOperation = JobOperation.DEPLOY) -> None:
        self._lock = Lock()
        self._state = JobSnapshot(
            uuid4(), project_id, operation=operation, phase=f"Preparing {operation.label.lower()}"
        )

    def snapshot(self) -> JobSnapshot:
        with self._lock:
            return self._state

    def phase(self, name: str, total: int | None = None, *, unit: str = "bytes") -> None:
        with self._lock:
            self._state = replace(
                self._state, phase=name, completed=0, total=total, unit=unit, current_file=""
            )

    def file(self, relative: str) -> None:
        with self._lock:
            self._state = replace(self._state, current_file=relative)

    def advance(self, amount: int) -> None:
        with self._lock:
            self._state = replace(self._state, completed=self._state.completed + amount)

    def cancel(self) -> JobSnapshot:
        with self._lock:
            if self._state.state == "running" and self._state.can_cancel:
                self._state = replace(self._state, cancel_requested=True, can_cancel=False)
            return self._state

    def _check(self) -> None:
        if self._state.cancel_requested:
            raise DeploymentCancelled(f"{self._state.operation.label} cancelled.")

    def checkpoint(self) -> None:
        with self._lock:
            self._check()

    def commit(self) -> None:
        with self._lock:
            self._check()
            self._state = replace(
                self._state,
                can_cancel=False,
                phase=f"Finalizing {self._state.operation.label.lower()}",
                completed=0,
                total=None,
                current_file="",
            )

    def rollback(self) -> None:
        with self._lock:
            self._state = replace(
                self._state,
                can_cancel=False,
                phase=self._state.operation.rollback_phase,
                completed=0,
                total=None,
                current_file="",
            )

    def finish(self, state: str, message: str, recovery_path: str = "") -> None:
        with self._lock:
            self._state = replace(
                self._state,
                state=state,
                can_cancel=False,
                message=message,
                current_file="",
                recovery_path=recovery_path,
            )


class DeploymentJobs:
    """One interactive deployment at a time; polling never accesses SQLite."""

    def __init__(self, service: DeploymentService) -> None:
        self._service = service
        self._lock = Lock()
        self._jobs: dict[UUID, JobControl] = {}

    def _active(self) -> JobSnapshot | None:
        for job in self._jobs.values():
            snapshot = job.snapshot()
            if snapshot.state == "running":
                return snapshot
        return None

    def active(self) -> JobSnapshot | None:
        with self._lock:
            return self._active()

    def _get(self, identity: UUID) -> JobControl:
        with self._lock:
            job = self._jobs.get(identity)
            if job is None:
                raise ProjectNotFound(
                    "Deployment operation is no longer available. Reload projects."
                )
            return job

    def status(self, identity: UUID) -> JobSnapshot:
        return self._get(identity).snapshot()

    def cancel(self, identity: UUID) -> JobSnapshot:
        return self._get(identity).cancel()

    def start(
        self, project_id: UUID, revision: int, *, expected_review: str | None = None
    ) -> JobSnapshot:
        return self._start(
            project_id,
            JobOperation.DEPLOY,
            lambda progress: self._service.deploy(
                project_id, revision, progress, expected_review=expected_review
            ),
        )

    def start_removal(
        self, project_id: UUID, identity: UUID, *, expected_review: str | None = None
    ) -> JobSnapshot:
        return self._start(
            project_id,
            JobOperation.REMOVE,
            lambda progress: self._service.remove(
                project_id, identity, progress, expected_review=expected_review
            ),
        )

    def _start(
        self,
        project_id: UUID,
        operation: JobOperation,
        work: Callable[[DeploymentProgress], Path | None],
    ) -> JobSnapshot:
        with self._lock:
            if self._active() is not None:
                raise RevisionConflict("A mod operation is already running. Return to Projects.")
            if len(self._jobs) >= MAX_JOBS:
                del self._jobs[next(iter(self._jobs))]
            job = JobControl(project_id, operation)
            identity = job.snapshot().id
            self._jobs[identity] = job
            try:
                Thread(target=self._run, args=(job, operation, work), daemon=True).start()
            except RuntimeError:
                job.finish("failed", f"Could not start {operation.label.lower()}. Reload projects.")
            return job.snapshot()

    @staticmethod
    def _run(
        job: JobControl, operation: JobOperation, work: Callable[[DeploymentProgress], Path | None]
    ) -> None:
        try:
            recovery = work(job)
        except DeploymentCancelled as error:
            job.finish("cancelled", str(error))
        except (PackageError, OSError) as error:
            job.finish("failed", str(error))
        except Exception as error:
            _log.error("Unexpected %s failure (%s)", operation.label.lower(), type(error).__name__)
            job.finish(
                "failed", f"{operation.label} interrupted. Reload projects and check for recovery."
            )
        else:
            message = operation.success_message
            if recovery is not None:
                message += f" External changes saved to: {recovery}"
            job.finish("succeeded", message, str(recovery) if recovery else "")
