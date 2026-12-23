"""Bounded, explicitly confirmed local batch operations on pinned project revisions."""

from dataclasses import dataclass, replace
from logging import getLogger
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic
from uuid import UUID, uuid4

from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import ProjectNotFound, RevisionConflict

MAX_BATCH_ITEMS = 10
RETENTION_SECONDS = 3600
log = getLogger(__name__)


@dataclass(frozen=True)
class BatchItem:
    project_id: UUID
    revision: int
    name: str
    version: str = ""
    output: str = ""
    status: str = "ready"
    message: str = ""
    duplicate_id: UUID | None = None


@dataclass(frozen=True)
class BatchSnapshot:
    id: UUID
    operation: str
    state: str
    items: tuple[BatchItem, ...]
    cancel_requested: bool = False

    @property
    def finished(self) -> int:
        return sum(
            item.status in {"succeeded", "failed", "skipped", "canceled"} for item in self.items
        )


@dataclass
class _Batch:
    owner: str
    snapshot: BatchSnapshot
    temporary: TemporaryDirectory[str]
    touched: float
    downloads: int = 0
    bytes_retained: int = 0


def parse_selection(values: list[str]) -> tuple[tuple[UUID, int], ...]:
    if not 1 <= len(values) <= MAX_BATCH_ITEMS:
        raise PackageError(f"Select 1 to {MAX_BATCH_ITEMS} projects.")
    try:
        selections = tuple(
            (UUID(value.split(":")[0]), int(value.split(":")[1]))
            for value in values
            if value.count(":") == 1
        )
    except ValueError as error:
        raise PackageError("Invalid project selection.") from error
    if (
        len(selections) != len(values)
        or any(not 1 <= revision <= 2**63 - 1 for _, revision in selections)
        or len({project for project, _ in selections}) != len(selections)
    ):
        raise PackageError("Invalid or duplicate project selection.")
    return selections


class BatchJobs:
    """One review or run at a time; private ZIPs retained until discard or expiry."""

    def __init__(self, projects: ProjectService, archive_limit: int) -> None:
        self._projects = projects
        self._archive_limit = archive_limit
        self._lock = Lock()
        self._batch: _Batch | None = None

    def busy(self) -> bool:
        with self._lock:
            return self._batch is not None and self._batch.snapshot.state == "running"

    def _cleanup(self) -> None:
        if self._batch is not None:
            self._batch.temporary.cleanup()
            self._batch = None

    def _expire(self) -> None:
        batch = self._batch
        if (
            batch is not None
            and batch.snapshot.state != "running"
            and not batch.downloads
            and monotonic() - batch.touched >= RETENTION_SECONDS
        ):
            self._cleanup()

    def _get(self, owner: str, batch_id: UUID) -> _Batch:
        self._expire()
        batch = self._batch
        if batch is None or batch.owner != owner or batch.snapshot.id != batch_id:
            raise ProjectNotFound("Batch not found or expired.")
        batch.touched = monotonic()
        return batch

    def current(self, owner: str) -> BatchSnapshot | None:
        with self._lock:
            self._expire()
            return (
                self._batch.snapshot
                if self._batch is not None and self._batch.owner == owner
                else None
            )

    def preview(self, owner: str, operation: str, values: list[str]) -> BatchSnapshot:
        if operation not in {"export", "duplicate"}:
            raise PackageError("Select a supported batch operation.")
        selections = parse_selection(values)
        with self._lock:
            self._expire()
            if self._batch is not None:
                raise RevisionConflict("Finish or discard the existing batch first.")
            items = tuple(
                self._preview_item(operation, project, revision) for project, revision in selections
            )
            snapshot = BatchSnapshot(uuid4(), operation, "review", items)
            self._batch = _Batch(
                owner, snapshot, TemporaryDirectory(prefix="ovgme-batch-"), monotonic()
            )
            return snapshot

    def _preview_item(self, operation: str, project_id: UUID, revision: int) -> BatchItem:
        item = BatchItem(project_id, revision, str(project_id))
        try:
            view = self._projects.view(project_id)
            item = replace(
                item, name=view.project.metadata.name, version=view.project.metadata.version or ""
            )
            if view.project.revision != revision:
                raise RevisionConflict("Project changed. Select the latest revision.")
            if operation == "export":
                if view.plan is None:
                    raise PackageError(view.validation_error or "Invalid package.")
                item = replace(item, output=view.project.metadata.filename)
            else:
                item = replace(item, output=view.project.metadata.name)
        except PackageError as error:
            return replace(item, status="blocked", message=str(error))
        except OSError:
            return replace(item, status="blocked", message="Cannot read project files.")
        return item

    def status(self, owner: str, batch_id: UUID) -> BatchSnapshot:
        with self._lock:
            return self._get(owner, batch_id).snapshot

    def start(self, owner: str, batch_id: UUID) -> None:
        with self._lock:
            batch = self._get(owner, batch_id)
            if batch.snapshot.state != "review":
                raise RevisionConflict("This batch was already confirmed.")
            batch.snapshot = replace(batch.snapshot, state="running")
            try:
                Thread(target=self._run, args=(batch,), daemon=True).start()
            except RuntimeError:
                batch.snapshot = replace(batch.snapshot, state="review")
                raise

    def _set_item(self, batch: _Batch, index: int, item: BatchItem) -> None:
        items = list(batch.snapshot.items)
        items[index] = item
        batch.snapshot = replace(batch.snapshot, items=tuple(items))

    def _run(self, batch: _Batch) -> None:
        for index in range(len(batch.snapshot.items)):
            with self._lock:
                item = batch.snapshot.items[index]
                if item.status == "blocked":
                    self._set_item(batch, index, replace(item, status="skipped"))
                    continue
                if batch.snapshot.cancel_requested:
                    self._set_item(batch, index, replace(item, status="canceled"))
                    continue
                self._set_item(batch, index, replace(item, status="running"))
            result = self._execute(batch, item)
            with self._lock:
                self._set_item(batch, index, result)
        with self._lock:
            batch.snapshot = replace(batch.snapshot, state="complete")
            batch.touched = monotonic()

    def _execute(self, batch: _Batch, item: BatchItem) -> BatchItem:
        directory: Path | None = None
        try:
            if batch.snapshot.operation == "duplicate":
                project = self._projects.duplicate(item.project_id, item.revision)
                return replace(item, status="succeeded", duplicate_id=project.id)
            # Reserve capacity for one full archive, including in-progress output.
            if batch.bytes_retained + self._archive_limit > 2 * self._archive_limit:
                return replace(item, status="skipped", message="Staging capacity reached.")
            directory = Path(batch.temporary.name) / str(item.project_id)
            directory.mkdir()
            path = self._projects.export(item.project_id, item.revision, directory)
            batch.bytes_retained += path.stat().st_size
            return replace(item, status="succeeded")
        except PackageError as error:
            message = str(error)
        except Exception:
            log.exception("Batch item failed: %s", item.project_id)
            message = "Operation failed. Check local logs."
        if directory is not None and directory.exists():
            try:
                rmtree(directory)
            except OSError:
                # Reserve the entire allowance if failed output cannot be removed.
                batch.bytes_retained += self._archive_limit
                log.exception("Cannot clean failed batch item: %s", item.project_id)
        return replace(item, status="failed", message=message)

    def cancel(self, owner: str, batch_id: UUID) -> None:
        with self._lock:
            batch = self._get(owner, batch_id)
            if batch.snapshot.state == "running":
                batch.snapshot = replace(batch.snapshot, cancel_requested=True)

    def acquire_download(self, owner: str, batch_id: UUID, project_id: UUID) -> Path:
        with self._lock:
            batch = self._get(owner, batch_id)
            for item in batch.snapshot.items:
                if (
                    item.project_id == project_id
                    and item.status == "succeeded"
                    and batch.snapshot.operation == "export"
                ):
                    path = Path(batch.temporary.name) / str(project_id) / item.output
                    if not path.is_file():
                        break
                    batch.downloads += 1
                    return path
            raise ProjectNotFound("Batch archive is not available.")

    def release_download(self, owner: str, batch_id: UUID) -> None:
        with self._lock:
            batch = self._get(owner, batch_id)
            batch.downloads -= 1

    def discard(self, owner: str, batch_id: UUID) -> None:
        with self._lock:
            batch = self._get(owner, batch_id)
            if batch.snapshot.state == "running" or batch.downloads:
                raise RevisionConflict("Wait for the batch and downloads to finish.")
            self._cleanup()
