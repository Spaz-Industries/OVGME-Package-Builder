"""Bounded, in-process deployment jobs for the interactive local workspace."""

from dataclasses import dataclass, replace
from logging import getLogger
from threading import Lock, Thread
from uuid import UUID, uuid4

from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.domain.deployment_progress import DeploymentCancelled, DeploymentProgress
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import ProjectNotFound, RevisionConflict

_log = getLogger(__name__)
MAX_JOBS = 32


@dataclass(frozen=True)
class JobSnapshot:
    id: UUID
    project_id: UUID
    state: str = "running"
    phase: str = "Preparing deployment"
    completed: int = 0
    total: int | None = None
    current_file: str = ""
    can_cancel: bool = True
    cancel_requested: bool = False
    message: str = ""


class JobControl(DeploymentProgress):
    """Synchronize observer updates and cancellation against the commit boundary."""

    def __init__(self, project_id: UUID) -> None:
        self._lock = Lock()
        self._state = JobSnapshot(uuid4(), project_id)

    def snapshot(self) -> JobSnapshot:
        with self._lock:
            return self._state

    def phase(self, name: str, total: int | None = None) -> None:
        with self._lock:
            self._state = replace(
                self._state, phase=name, completed=0, total=total, current_file=""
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
            raise DeploymentCancelled("Deployment cancelled.")

    def checkpoint(self) -> None:
        with self._lock:
            self._check()

    def commit(self) -> None:
        with self._lock:
            self._check()
            self._state = replace(
                self._state,
                can_cancel=False,
                phase="Finalizing deployment",
                completed=0,
                total=None,
                current_file="",
            )

    def rollback(self) -> None:
        with self._lock:
            self._state = replace(
                self._state,
                can_cancel=False,
                phase="Restoring original files",
                completed=0,
                total=None,
                current_file="",
            )

    def finish(self, state: str, message: str) -> None:
        with self._lock:
            self._state = replace(
                self._state, state=state, can_cancel=False, message=message, current_file=""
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

    def start(self, project_id: UUID, revision: int) -> JobSnapshot:
        with self._lock:
            if self._active() is not None:
                raise RevisionConflict("A deployment is already running. Return to Projects.")
            if len(self._jobs) >= MAX_JOBS:
                del self._jobs[next(iter(self._jobs))]
            job = JobControl(project_id)
            identity = job.snapshot().id
            self._jobs[identity] = job
            try:
                Thread(target=self._run, args=(job, project_id, revision), daemon=True).start()
            except RuntimeError:
                job.finish("failed", "Could not start deployment. Reload projects and try again.")
            return job.snapshot()

    def _run(self, job: JobControl, project_id: UUID, revision: int) -> None:
        try:
            self._service.deploy(project_id, revision, progress=job)
        except DeploymentCancelled as error:
            job.finish("cancelled", str(error))
        except (PackageError, OSError) as error:
            job.finish("failed", str(error))
        except Exception as error:
            _log.error("Unexpected deployment failure (%s)", type(error).__name__)
            job.finish("failed", "Deployment interrupted. Reload projects and check for recovery.")
        else:
            job.finish("succeeded", "Mod deployed. Original files are backed up.")
