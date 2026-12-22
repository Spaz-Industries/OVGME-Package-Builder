"""Journaled local file replacement. Never execute, follow links, or erase foreign files."""

import hashlib
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from uuid import UUID, uuid4

from ovgme_builder.domain.deployment import Deployment, DeploymentState, InstalledFile
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PayloadEntry
from ovgme_builder.domain.paths import PackageError, path_parts, windows_key
from ovgme_builder.domain.project import Project
from ovgme_builder.infrastructure.filesystem import directory_chain, safe_stat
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


def _hash(path: Path) -> str:
    directory_chain(path.parent)
    if safe_stat(path)[0]:
        raise PackageError(f"Expected a regular file: {path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _current(root: Path, relative: str) -> str | None:
    info = _existing(root, relative)
    return None if info is None else _hash(root.joinpath(*path_parts(relative)))


def _copy(source: Path, target: Path) -> str:
    directory_chain(source.parent)
    if safe_stat(source)[0]:
        raise PackageError("Cannot back up a directory as a file.")
    directory_chain(target.parent)
    with source.open("rb") as reader, target.open("wb") as writer:
        shutil.copyfileobj(reader, writer, 1024 * 1024)
        writer.flush()
        os.fsync(writer.fileno())
    shutil.copystat(source, target)
    return _hash(target)


def _replace(source: Path, root: Path, relative: str, expected: str | None) -> None:
    target = root.joinpath(*path_parts(relative))
    directory_chain(target.parent)
    fd, name = mkstemp(prefix=".ovgme-", dir=target.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        _copy(source, temporary)
        if _current(root, relative) != expected:
            raise PackageError(f"Destination changed during operation: {relative}")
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
    ) -> Deployment:
        return self._prepare(uuid4(), project, root, payload, entries)

    def _prepare(
        self,
        identity: UUID,
        project: Project,
        root: Path,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
    ) -> Deployment:
        stage = self._stage(identity)
        directory_chain(stage.parent)
        stage.mkdir()
        try:
            (stage / "new").mkdir()
            (stage / "original").mkdir()
            files, created = self._collect(stage, root, payload, entries)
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

    def _collect(
        self,
        stage: Path,
        root: Path,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
    ) -> tuple[tuple[InstalledFile, ...], tuple[str, ...]]:
        files: list[InstalledFile] = []
        created: list[str] = []
        original_bytes = 0
        for entry in entries:
            info = _existing(root, entry.path)
            if entry.directory:
                if info is None:
                    created.append(entry.path)
                elif not info[0]:
                    raise PackageError(f"Destination file conflicts with folder: {entry.path}")
                continue
            if info is not None and info[0]:
                raise PackageError(f"Destination folder conflicts with file: {entry.path}")
            number = str(len(files))
            original = None
            if info is not None:
                original_bytes += info[1]
                self._limits.check_total(original_bytes)
                original = _copy(
                    root.joinpath(*path_parts(entry.path)), stage / "original" / number
                )
            installed = _copy(payload.joinpath(*path_parts(entry.path)), stage / "new" / number)
            files.append(InstalledFile(entry.path, installed, original))
        return tuple(files), tuple(created)

    def apply(self, item: Deployment) -> None:
        root = _root(item)
        stage = self._stage(item.id)
        for number, file in enumerate(item.files):
            if _current(root, file.path) != file.original_hash:
                raise PackageError(f"Destination changed before deployment: {file.path}")
            if _hash(stage / "new" / str(number)) != file.installed_hash:
                raise PackageError("Staged deployment content is damaged.")
            self._check_backup(stage, number, file)
        for relative in item.created_dirs:
            path = root.joinpath(*path_parts(relative))
            directory_chain(path.parent)
            path.mkdir()
        for number, file in enumerate(item.files):
            if file.installed_hash != file.original_hash:
                _replace(stage / "new" / str(number), root, file.path, file.original_hash)

    def _check_backup(self, stage: Path, number: int, file: InstalledFile) -> None:
        if file.original_hash is not None:
            if _hash(stage / "original" / str(number)) != file.original_hash:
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
