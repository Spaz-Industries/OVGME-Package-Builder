"""One-shot form receipts for operations that create independent projects."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from uuid import uuid4

from ovgme_builder.domain.project import RevisionConflict

MAX_RECEIPTS = 2048


@dataclass
class Submission:
    owner: str
    action: str
    started: bool = False
    active: bool = False
    results: tuple[tuple[str, str], ...] = ()


class FormSubmissions:
    """Only issued forms can mutate; never evict or reuse a running submission.

    Receipts live for the local server session. Evicted or stale forms must reload,
    rather than silently creating another project. No project name is made unique.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._receipts: dict[str, Submission] = {}

    def issue(self, owner: str, action: str) -> str:
        with self._lock:
            if len(self._receipts) >= MAX_RECEIPTS:
                oldest = next(
                    (key for key, receipt in self._receipts.items() if not receipt.active), None
                )
                if oldest is None:
                    raise RevisionConflict("Too many operations are running. Wait and reload.")
                del self._receipts[oldest]
            identity = uuid4().hex
            self._receipts[identity] = Submission(owner, action)
            return identity

    def _find(self, identity: str, owner: str, action: str) -> Submission:
        receipt = self._receipts.get(identity)
        if receipt is None or receipt.owner != owner or receipt.action != action:
            raise RevisionConflict("This form is no longer valid. Reload before continuing.")
        return receipt

    @contextmanager
    def claim(self, identity: str, owner: str, action: str) -> Iterator[Submission]:
        with self._lock:
            receipt = self._find(identity, owner, action)
            if receipt.started:
                raise RevisionConflict(
                    "This form was already submitted. Check Projects before retrying."
                )
            if any(item.active and item.action == action for item in self._receipts.values()):
                raise RevisionConflict("This operation is already running. Wait before retrying.")
            receipt.started = receipt.active = True
        try:
            yield receipt
        finally:
            # Even a failed or interrupted request may have committed work.
            # The form stays consumed; a deliberate new attempt needs a fresh form.
            with self._lock:
                receipt.active = False

    def results(self, identity: str, owner: str, action: str) -> tuple[tuple[str, str], ...]:
        with self._lock:
            receipt = self._find(identity, owner, action)
            if receipt.active or not receipt.started:
                raise RevisionConflict("This operation has not finished.")
            return receipt.results
