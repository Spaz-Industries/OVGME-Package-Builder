"""Journaled local file replacement. Never execute, follow links, or erase foreign files."""

import hashlib
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from uuid import UUID, uuid4

from ovgme_builder.domain.deployment import Deployment, DeploymentState, InstalledFile
from ovgme_builder.domain.deployment_progress import NO_PROGRESS, DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PayloadEntry
from ovgme_builder.domain.paths import PackageError, path_parts, windows_key
from ovgme_builder.domain.project import Project
from ovgme_builder.infrastructure.filesystem import (
    CHUNK_SIZE,
    directory_chain,
    iter_exact,
    safe_stat,
)
from ovgme_builder.infrastructure.local_paths import directory


def _identity(root: Path) -> tuple[int, int]:
    directory_chain(root)
    info = root.stat()
    return info.st_dev, info.st_ino


def _root(item: Deployment) -> Path:
    root = directory(item.root)
    if _identity(root) != item.root_identity:
        raise PackageError("Deployment destination directory has been replaced; restore it first.")
    return root


def _existing(root: Path, relative: str) -> tuple[bool, int] | None:
    """Detect exact spelling, case aliases, hard links and non-directory parents."""
    directory_chain(root)
    path = root
    parts = path_parts(relative)
    for position, part in enumerate(parts):
        matches = [
            entry for entry in path.iterdir() if windows_key(entry.name) == windows_key(part)
        ]
        if not matches:
            return None
        if len(matches) != 1 or matches[0].name != part:
            raise PackageError(
                f"Destination path spelling conflicts with an existing entry: {relative}"
            )
        path = matches[0]
        info = safe_stat(path)
        if position < len(parts) - 1 and not info[0]:
            raise PackageError(f"Destination parent is a file: {relative}")
    return safe_stat(path)


def _hash(path: Path, progress: DeploymentProgress = NO_PROGRESS) -> str:
    directory_chain(path.parent)
    if safe_stat(path)[0]:
        raise PackageError(f"Expected a regular file: {path.name}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            progress.checkpoint()
            digest.update(chunk)
    return digest.hexdigest()


def _current(root: Path, relative: str, progress: DeploymentProgress = NO_PROGRESS) -> str | None:
    info = _existing(root, relative)
    return None if info is None else _hash(root.joinpath(*path_parts(relative)), progress)


def _copy(
    source: Path,
    target: Path,
    progress: DeploymentProgress = NO_PROGRESS,
    expected_size: int | None = None,
) -> str:
    directory_chain(source.parent)
    is_directory, size = safe_stat(source)
    if is_directory:
        raise PackageError("Cannot back up a directory as a file.")
    if expected_size is not None and size != expected_size:
        raise PackageError(f"Source changed before copying: {source.name}")
    directory_chain(target.parent)
    with source.open("rb") as reader, target.open("wb") as writer:
        for chunk in iter_exact(reader, size):
            progress.checkpoint()
            writer.write(chunk)
            progress.advance(len(chunk))
        writer.flush()
        os.fsync(writer.fileno())
    progress.checkpoint()
    shutil.copystat(source, target)
    return _hash(target, progress)


def _replace(
    source: Path,
    root: Path,
    relative: str,
    expected: str | None,
    progress: DeploymentProgress = NO_PROGRESS,
    expected_size: int | None = None,
) -> None:
    target = root.joinpath(*path_parts(relative))
    directory_chain(target.parent)
    fd, name = mkstemp(prefix=".ovgme-", dir=target.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        _copy(source, temporary, progress, expected_size)
        if _current(root, relative, progress) != expected:
            raise PackageError(f"Destination changed during operation: {relative}")
        progress.checkpoint()
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


class DeploymentFiles:
    def __init__(self, private: Path, limits: ArchiveLimits) -> None:
        self._root = private / "deployments"
        self._limits = limits
        directory_chain(self._root, create=True)

    def _stage(self, identity: UUID) -> Path:
        return self._root / identity.hex

    def prepare(
        self,
        project: Project,
        root: Path,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
        progress: DeploymentProgress = NO_PROGRESS,
    ) -> Deployment:
        return self._prepare(uuid4(), project, root, payload, entries, progress)

    def _prepare(
        self,
        identity: UUID,
        project: Project,
        root: Path,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
        progress: DeploymentProgress,
    ) -> Deployment:
        stage = self._stage(identity)
        directory_chain(stage.parent)
        stage.mkdir()
        try:
            (stage / "new").mkdir()
            (stage / "original").mkdir()
            files, created = self._collect(stage, root, payload, entries, progress)
            return Deployment(
                identity,
                project.id,
                project.revision,
                project.metadata.version,
                str(root),
                _identity(root),
                datetime.now(UTC),
                DeploymentState.DEPLOYING,
                files,
                created,
            )
        except BaseException:
            self.discard(identity)
            raise

    def _inspect_destination(
        self,
        root: Path,
        entries: tuple[PayloadEntry, ...],
        progress: DeploymentProgress,
    ) -> tuple[list[tuple[PayloadEntry, int | None]], tuple[str, ...]]:
        planned: list[tuple[PayloadEntry, int | None]] = []
        created: list[str] = []
        original_bytes = 0
        for entry in entries:
            progress.checkpoint()
            info = _existing(root, entry.path)
            if entry.directory:
                if info is None:
                    created.append(entry.path)
                elif not info[0]:
                    raise PackageError(f"Destination file conflicts with folder: {entry.path}")
                continue
            if info is not None and info[0]:
                raise PackageError(f"Destination folder conflicts with file: {entry.path}")
            original_size = info[1] if info is not None else None
            original_bytes += original_size or 0
            self._limits.check_total(original_bytes)
            planned.append((entry, original_size))
        return planned, tuple(created)

    def _collect(
        self,
        stage: Path,
        root: Path,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
        progress: DeploymentProgress,
    ) -> tuple[tuple[InstalledFile, ...], tuple[str, ...]]:
        planned, created = self._inspect_destination(root, entries, progress)
        progress.phase(
            "Staging files and backing up originals",
            sum(entry.size + (original_size or 0) for entry, original_size in planned),
        )
        files: list[InstalledFile] = []
        for index, (entry, original_size) in enumerate(planned):
            progress.checkpoint()
            progress.file(entry.path)
            number = str(index)
            original = None
            if original_size is not None:
                original = _copy(
                    root.joinpath(*path_parts(entry.path)),
                    stage / "original" / number,
                    progress,
                    original_size,
                )
            installed = _copy(
                payload.joinpath(*path_parts(entry.path)),
                stage / "new" / number,
                progress,
                entry.size,
            )
            files.append(InstalledFile(entry.path, installed, original))
        return tuple(files), created

    def apply(self, item: Deployment, progress: DeploymentProgress = NO_PROGRESS) -> None:
        root = _root(item)
        stage = self._stage(item.id)
        progress.phase("Verifying destination and backups")
        for number, file in enumerate(item.files):
            progress.checkpoint()
            progress.file(file.path)
            if _current(root, file.path, progress) != file.original_hash:
                raise PackageError(f"Destination changed before deployment: {file.path}")
            if _hash(stage / "new" / str(number), progress) != file.installed_hash:
                raise PackageError("Staged deployment content is damaged.")
            self._check_backup(stage, number, file, progress)
        sizes = {
            number: safe_stat(stage / "new" / str(number))[1]
            for number, file in enumerate(item.files)
            if file.installed_hash != file.original_hash
        }
        progress.phase("Copying files to destination", sum(sizes.values()))
        for relative in item.created_dirs:
            progress.checkpoint()
            path = root.joinpath(*path_parts(relative))
            directory_chain(path.parent)
            path.mkdir()
        for number, file in enumerate(item.files):
            progress.checkpoint()
            if number in sizes:
                progress.file(file.path)
                _replace(
                    stage / "new" / str(number),
                    root,
                    file.path,
                    file.original_hash,
                    progress,
                    sizes[number],
                )

    def _check_backup(
        self,
        stage: Path,
        number: int,
        file: InstalledFile,
        progress: DeploymentProgress = NO_PROGRESS,
    ) -> None:
        if file.original_hash is not None:
            if _hash(stage / "original" / str(number), progress) != file.original_hash:
                raise PackageError(f"Original backup is damaged: {file.path}")

    def verify_restore(self, item: Deployment) -> None:
        root = _root(item)
        stage = self._stage(item.id)
        for number, file in enumerate(item.files):
            current = _current(root, file.path)
            if current not in (file.installed_hash, file.original_hash):
                raise PackageError(
                    f"File changed outside the builder; no files removed: {file.path}"
                )
            self._check_backup(stage, number, file)
        for relative in item.created_dirs:
            info = _existing(root, relative)
            if info is not None and not info[0]:
                raise PackageError(f"Deployment folder has been replaced by a file: {relative}")

    def restore(self, item: Deployment) -> None:
        self.verify_restore(item)
        root = _root(item)
        stage = self._stage(item.id)
        for number, file in enumerate(item.files):
            current = _current(root, file.path)
            if current == file.original_hash:
                continue
            if current != file.installed_hash:
                raise PackageError(f"Destination changed during removal: {file.path}")
            if file.original_hash is None:
                root.joinpath(*path_parts(file.path)).unlink()
            else:
                _replace(stage / "original" / str(number), root, file.path, current)
        # Only empty directories created by this deployment; never recursively delete.
        for relative in reversed(item.created_dirs):
            info = _existing(root, relative)
            if info is not None:
                folder = root.joinpath(*path_parts(relative))
                if not any(folder.iterdir()):
                    folder.rmdir()

    def discard(self, identity: UUID) -> None:
        stage = self._stage(identity)
        directory_chain(stage)
        shutil.rmtree(stage)
