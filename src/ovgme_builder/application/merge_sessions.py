"""One bounded, private update stage; no database changes until confirmation."""

from collections.abc import Iterator
from contextlib import contextmanager
from logging import getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

from ovgme_builder.domain.deployment_progress import DeploymentCancelled, DeploymentProgress
from ovgme_builder.domain.merge import MergePreview
from ovgme_builder.domain.package import PayloadEntry
from ovgme_builder.domain.project import RevisionConflict


class MergeStage(DeploymentProgress):
    def __init__(self, owner: str, project_id: UUID, revision: int, token: str) -> None:
        self.owner, self.project_id, self.revision, self.token = owner, project_id, revision, token
        self.temporary = TemporaryDirectory[str](prefix="ovgme-merge-")
        self.root = Path(self.temporary.name).resolve() / "payload"
        self.root.mkdir()
        self.entries: tuple[PayloadEntry, ...] = ()
        self.preview: MergePreview | None = None
        self.preview_key = ""
        self.active = True
        self.touched = monotonic()
        self._lock = Lock()
        self._cancelled = False
        self._committing = False
        self._phase = "Preparing update"
        self._total: int | None = None
        self._done = 0

    def phase(self, name: str, total: int | None = None, *, unit: str = "bytes") -> None:
        with self._lock:
            self._phase, self._total, self._done = name, total, 0

    def advance(self, amount: int) -> None:
        with self._lock:
            self._done += amount

    def checkpoint(self) -> None:
        with self._lock:
            if self._cancelled:
                raise DeploymentCancelled("Merge update canceled; no revision was published")

    def commit(self) -> None:
        with self._lock:
            if self._cancelled:
                raise DeploymentCancelled("Merge update canceled; no revision was published")
            self._committing = True
            self._phase, self._total = "Publishing revision", None

    def cancel(self) -> None:
        with self._lock:
            if self._committing:
                raise RevisionConflict("Revision publication has started; wait for the result")
            self._cancelled = True

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "phase": self._phase,
                "total": self._total,
                "done": self._done,
                "cancelable": not self._committing and not self._cancelled,
            }


class MergeSessions:
    """Single operation per local server; expired idle stages are reclaimed on access."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._stage: MergeStage | None = None

    def _discard(self) -> None:
        if self._stage is not None:
            stage = self._stage
            self._stage = None
            try:
                stage.temporary.cleanup()
            except OSError as error:
                getLogger(__name__).warning(
                    "Merge staging cleanup deferred (%s)", type(error).__name__
                )

    def _expire(self) -> None:
        stage = self._stage
        if stage and not stage.active and monotonic() - stage.touched > 3600:
            self._discard()

    def _find(self, owner: str, project_id: UUID, token: str) -> MergeStage:
        self._expire()
        stage = self._stage
        if stage is None or (stage.owner, stage.project_id, stage.token) != (
            owner,
            project_id,
            token,
        ):
            raise RevisionConflict("Update stage not found or expired; start a new review")
        return stage

    @contextmanager
    def start(
        self, owner: str, project_id: UUID, revision: int, token: str
    ) -> Iterator[MergeStage]:
        with self._lock:
            self._expire()
            if self._stage and self._stage.active:
                raise RevisionConflict("An update operation is already running")
            self._discard()
            stage = self._stage = MergeStage(owner, project_id, revision, token)
        try:
            yield stage
            with self._lock:
                stage.checkpoint()
                stage.active = False
                stage.touched = monotonic()
        except BaseException:
            with self._lock:
                self._discard()
            raise

    def inspect(self, owner: str, project_id: UUID, token: str) -> MergeStage:
        with self._lock:
            stage = self._find(owner, project_id, token)
            if stage.active:
                raise RevisionConflict("Update operation is running")
            return stage

    @contextmanager
    def mapping(self, owner: str, project_id: UUID, token: str) -> Iterator[MergeStage]:
        with self._lock:
            stage = self._find(owner, project_id, token)
            if stage.active:
                raise RevisionConflict("Update operation is running")
            stage.active = True
            stage.preview = None
            stage.preview_key = ""
        try:
            yield stage
            stage.checkpoint()
            stage.preview_key = uuid4().hex
        finally:
            with self._lock:
                if not stage.status()["cancelable"]:
                    self._discard()
                else:
                    stage.active = False
                    stage.touched = monotonic()

    def review(self, owner: str, project_id: UUID, token: str) -> tuple[int, MergePreview, str]:
        with self._lock:
            stage = self._find(owner, project_id, token)
            if stage.active or stage.preview is None:
                raise RevisionConflict("Update review is not ready")
            return stage.revision, stage.preview, stage.preview_key

    @contextmanager
    def apply(
        self, owner: str, project_id: UUID, token: str, preview_key: str
    ) -> Iterator[MergeStage]:
        with self._lock:
            stage = self._find(owner, project_id, token)
            if stage.active or stage.preview is None or stage.preview_key != preview_key:
                raise RevisionConflict("Update review changed or is not ready; reload the review")
            stage.active = True
        try:
            yield stage
        finally:
            with self._lock:
                self._discard()

    def status(self, owner: str, project_id: UUID, token: str) -> dict[str, object]:
        with self._lock:
            return self._find(owner, project_id, token).status()

    def cancel(self, owner: str, project_id: UUID, token: str) -> None:
        with self._lock:
            stage = self._find(owner, project_id, token)
            stage.cancel()
            if not stage.active:
                self._discard()
