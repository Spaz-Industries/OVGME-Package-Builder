"""Deployment progress and cancellation contract, independent of Flask or threads."""

from ovgme_builder.domain.paths import PackageError


class DeploymentCancelled(PackageError):
    """The requested operation was cancelled at a safe checkpoint."""


class DeploymentProgress:
    """Default no-op observer for synchronous callers."""

    def phase(self, name: str, total: int | None = None, *, unit: str = "bytes") -> None: ...

    def file(self, relative: str) -> None: ...

    def advance(self, amount: int) -> None: ...

    def checkpoint(self) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


NO_PROGRESS = DeploymentProgress()
