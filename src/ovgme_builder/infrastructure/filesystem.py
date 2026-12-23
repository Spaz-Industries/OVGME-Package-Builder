"""Controlled-storage filesystem primitives; never follow untrusted links."""

import hashlib
import io
import stat
from collections.abc import Buffer, Iterator
from pathlib import Path
from typing import IO

from ovgme_builder.domain.deployment_progress import NO_PROGRESS, DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PayloadEntry
from ovgme_builder.domain.paths import PackageError

CHUNK_SIZE = 1024 * 1024


def safe_stat(path: Path) -> tuple[bool, int]:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise PackageError(f"Symbolic link or reparse point not allowed: {path.name}")
    if stat.S_ISDIR(info.st_mode):
        return True, 0
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise PackageError(f"Only single-link regular files are supported: {path.name}")
    return False, info.st_size


def require_directory(path: Path) -> None:
    directory, _ = safe_stat(path)
    if not directory:
        raise PackageError(f"Expected a controlled storage directory: {path.name}")


def require_new(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise PackageError(f"Destination already exists: {path.name}")


def scan_payload(root: Path, limits: ArchiveLimits) -> Iterator[PayloadEntry]:
    require_directory(root)
    pending = [root]
    count = 0
    total = 0
    while pending:
        for path in pending.pop().iterdir():
            count += 1
            limits.check_count(count)
            directory, size = safe_stat(path)
            entry = PayloadEntry(path.relative_to(root).as_posix(), directory, size)
            limits.check_entry(size, size)
            total += size
            limits.check_total(total)
            if directory:
                pending.append(path)
            yield entry


def iter_exact(source: IO[bytes], expected: int) -> Iterator[bytes]:
    """Bound actual output, check short/overlong streams, and never buffer whole files."""
    remaining = expected
    while remaining:
        chunk = source.read(min(CHUNK_SIZE, remaining))
        if not chunk:
            raise PackageError("Entry is truncated or source changed while reading")
        yield chunk
        remaining -= len(chunk)
    if source.read(1):
        raise PackageError("Entry exceeds declared size or source changed while reading")


def hash_file(
    path: Path, progress: DeploymentProgress = NO_PROGRESS, *, expected_size: int | None = None
) -> str:
    directory_chain(path.parent)
    is_directory, size = safe_stat(path)
    if is_directory:
        raise PackageError(f"Expected a regular file: {path.name}")
    if expected_size is not None and size != expected_size:
        raise PackageError(f"File changed while reviewing: {path.name}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter_exact(stream, size):
            progress.checkpoint()
            digest.update(chunk)
    return digest.hexdigest()


def copy_exact(source: IO[bytes], sink: IO[bytes], expected: int) -> None:
    for chunk in iter_exact(source, expected):
        sink.write(chunk)


class LimitedArchiveFile(io.FileIO):
    """A seekable classic-ZIP staging file with an enforced compressed-byte ceiling."""

    def __init__(self, path: Path, limits: ArchiveLimits) -> None:
        super().__init__(path, "xb")
        self._limits = limits

    def write(self, buffer: Buffer, /) -> int:
        self._limits.check_archive(self.tell() + memoryview(buffer).nbytes)
        return super().write(buffer)


def directory_chain(path: Path, *, create: bool = False) -> None:
    """Check every ancestor, optionally creating missing directories top-down."""
    absolute = path.absolute()
    for directory in (*reversed(absolute.parents), absolute):
        if create and not directory.exists() and not directory.is_symlink():
            directory.mkdir(exist_ok=True)
        require_directory(directory)
