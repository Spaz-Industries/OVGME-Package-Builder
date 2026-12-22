"""Journaled local file replacement. Never execute, follow links, or erase foreign files."""

import hashlib
import os
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from uuid import UUID, uuid4

from ovgme_builder.domain.comparison import (
    Change,
    Comparison,
    ComparisonRow,
    LiveState,
    review_token,
)
from ovgme_builder.domain.deployment import Deployment, DeploymentState, InstalledFile
from ovgme_builder.domain.deployment_progress import NO_PROGRESS, DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PayloadEntry
from ovgme_builder.domain.paths import PackageError, path_parts, windows_key
from ovgme_builder.domain.project import Project
from ovgme_builder.infrastructure.filesystem import (
    directory_chain,
    iter_exact,
    safe_stat,
)
from ovgme_builder.infrastructure.local_paths import directory, key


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


def _hash(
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


@dataclass
class RemovalChanges:
    """Changes made by this removal attempt, not earlier interrupted attempts."""

    files: list[int] = field(default_factory=list)
    directories: list[str] = field(default_factory=list)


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

    def preview(
        self,
        project: Project,
        root: Path,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
        blockers: tuple[str, ...],
    ) -> Comparison:
        """Inspect the exact same paths/backup limits as preparation, without staging."""
        identity = _identity(root)
        planned, created = self._inspect_destination(root, entries, NO_PROGRESS)
        files = tuple(
            self._review_file(root, payload, entry, original_size)
            for entry, original_size in planned
        )
        rows = [ComparisonRow(file.path, _destination_change(file)) for file in files]
        created_set = set(created)
        rows.extend(
            ComparisonRow(
                entry.path,
                Change.CREATE_FOLDER if entry.path in created_set else Change.EXISTING_FOLDER,
            )
            for entry in entries
            if entry.directory
        )
        token = (
            None
            if blockers
            else review_token(project.id, project.revision, str(root), identity, files, created)
        )
        return Comparison(
            str(root),
            project.revision,
            project.metadata.version,
            tuple(sorted(rows, key=lambda row: row.path)),
            blockers,
            token,
        )

    @staticmethod
    def _review_file(
        root: Path, payload: Path, entry: PayloadEntry, original_size: int | None
    ) -> InstalledFile:
        parts = path_parts(entry.path)
        original = (
            None
            if original_size is None
            else _hash(root.joinpath(*parts), expected_size=original_size)
        )
        return InstalledFile(
            entry.path, _hash(payload.joinpath(*parts), expected_size=entry.size), original
        )

    def compare_installed(
        self,
        project: Project,
        item: Deployment,
        payload: Path,
        entries: tuple[PayloadEntry, ...],
    ) -> Comparison:
        """Compare file bytes against the journal, independently of live modifications."""
        root = _root(item)
        proposed = {windows_key(entry.path): entry for entry in entries if not entry.directory}
        budget = _LiveBudget(self._limits.max_total_bytes)
        rows = [
            self._compare_file(
                root, payload, file, proposed.pop(windows_key(file.path), None), budget
            )
            for file in item.files
        ]
        rows.extend(ComparisonRow(entry.path, Change.ADD) for entry in proposed.values())
        return Comparison(
            item.root,
            project.revision,
            project.metadata.version,
            tuple(sorted(rows, key=lambda row: row.path)),
            installed_revision=item.revision,
            installed_version=item.version,
            destination_changed=project.destination.root is None
            or key(Path(project.destination.root)) != key(root),
        )

    @staticmethod
    def _compare_file(
        root: Path,
        payload: Path,
        file: InstalledFile,
        proposed: PayloadEntry | None,
        budget: "_LiveBudget",
    ) -> ComparisonRow:
        change, detail = _installed_change(payload, file, proposed)
        try:
            current = budget.digest(root, file.path)
        except (PackageError, OSError) as error:
            return ComparisonRow(file.path, change, LiveState.UNSAFE, f"{detail} {error}".strip())
        state = _live_state(current, file)
        return ComparisonRow(file.path, change, state, detail)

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

    def verify_restore(
        self, item: Deployment, progress: DeploymentProgress = NO_PROGRESS
    ) -> dict[int, int | None]:
        """Preflight every entry; return originals to copy (size) or files to delete (None)."""
        root = _root(item)
        stage = self._stage(item.id)
        progress.phase("Verifying installed files and backups")
        pending: dict[int, int | None] = {}
        for number, file in enumerate(item.files):
            progress.checkpoint()
            progress.file(file.path)
            current = _current(root, file.path, progress)
            if current not in (file.installed_hash, file.original_hash):
                raise PackageError(
                    f"File changed outside the builder; no files removed: {file.path}"
                )
            self._check_backup(stage, number, file, progress)
            if current != file.original_hash:
                pending[number] = (
                    None
                    if file.original_hash is None
                    else safe_stat(stage / "original" / str(number))[1]
                )
        for relative in item.created_dirs:
            progress.checkpoint()
            info = _existing(root, relative)
            if info is not None and not info[0]:
                raise PackageError(f"Deployment folder has been replaced by a file: {relative}")
        return pending

    def restore(
        self,
        item: Deployment,
        progress: DeploymentProgress = NO_PROGRESS,
        changes: RemovalChanges | None = None,
    ) -> None:
        pending = self.verify_restore(item, progress)
        root = _root(item)
        stage = self._stage(item.id)
        changes = changes if changes is not None else RemovalChanges()
        originals = {number: size for number, size in pending.items() if size is not None}
        progress.phase("Restoring original files", sum(originals.values()))
        for number, size in originals.items():
            progress.checkpoint()
            file = item.files[number]
            progress.file(file.path)
            _replace(
                stage / "original" / str(number),
                root,
                file.path,
                file.installed_hash,
                progress,
                size,
            )
            changes.files.append(number)
        deletions = [number for number, size in pending.items() if size is None]
        progress.phase(
            "Removing installed files and checking folders",
            len(deletions) + len(item.created_dirs),
            unit="items",
        )
        for number in deletions:
            progress.checkpoint()
            file = item.files[number]
            progress.file(file.path)
            if _current(root, file.path, progress) != file.installed_hash:
                raise PackageError(f"Destination changed during removal: {file.path}")
            progress.checkpoint()
            root.joinpath(*path_parts(file.path)).unlink()
            changes.files.append(number)
            progress.advance(1)
        self._remove_created_dirs(item, root, progress, changes)

    @staticmethod
    def _remove_created_dirs(
        item: Deployment, root: Path, progress: DeploymentProgress, changes: RemovalChanges
    ) -> None:
        # Only empty directories created by this deployment; never recursively delete.
        for relative in reversed(item.created_dirs):
            progress.checkpoint()
            progress.file(relative)
            info = _existing(root, relative)
            if info is not None:
                if not info[0]:
                    raise PackageError(f"Deployment folder has been replaced by a file: {relative}")
                folder = root.joinpath(*path_parts(relative))
                if not any(folder.iterdir()):
                    progress.checkpoint()
                    folder.rmdir()
                    changes.directories.append(relative)
            progress.advance(1)

    def undo_removal(self, item: Deployment, changes: RemovalChanges) -> None:
        """Undo exactly this attempt, not pre-existing partially restored files."""
        root = _root(item)
        stage = self._stage(item.id)
        # Check every changed destination and staged installed file before touching anything.
        for number in changes.files:
            file = item.files[number]
            if _current(root, file.path) != file.original_hash:
                raise PackageError(f"Destination changed during cancellation: {file.path}")
            if _hash(stage / "new" / str(number)) != file.installed_hash:
                raise PackageError(f"Staged deployment content is damaged: {file.path}")
        for relative in changes.directories:
            if _existing(root, relative) is not None:
                raise PackageError(f"Destination folder changed during cancellation: {relative}")
        for relative in reversed(changes.directories):
            path = root.joinpath(*path_parts(relative))
            directory_chain(path.parent)
            path.mkdir()
        for number in changes.files:
            file = item.files[number]
            _replace(stage / "new" / str(number), root, file.path, file.original_hash)

    def discard(self, identity: UUID) -> None:
        stage = self._stage(identity)
        directory_chain(stage)
        shutil.rmtree(stage)


def _destination_change(file: InstalledFile) -> Change:
    if file.original_hash is None:
        return Change.ADD
    return Change.IDENTICAL if file.installed_hash == file.original_hash else Change.REPLACE


def _installed_change(
    payload: Path, file: InstalledFile, proposed: PayloadEntry | None
) -> tuple[Change, str]:
    if proposed is None:
        return Change.REMOVE, ""
    if proposed.path != file.path:
        return Change.CHANGED, f"Proposed spelling: {proposed.path}"
    if (
        _hash(payload.joinpath(*path_parts(proposed.path)), expected_size=proposed.size)
        != file.installed_hash
    ):
        return Change.CHANGED, ""
    return Change.IDENTICAL, ""


def _live_state(current: str | None, file: InstalledFile) -> LiveState:
    if current is None:
        return LiveState.MISSING
    return LiveState.MATCHES if current == file.installed_hash else LiveState.MODIFIED


@dataclass
class _LiveBudget:
    """External files may have grown beyond the normal package/backup limit."""

    remaining: int

    def digest(self, root: Path, relative: str) -> str | None:
        info = _existing(root, relative)
        if info is None:
            return None
        directory, size = info
        if directory:
            raise PackageError("Installed file has been replaced by a folder.")
        if size > self.remaining:
            raise PackageError("Live comparison byte limit exceeded; file not read.")
        self.remaining -= size
        return _hash(root.joinpath(*path_parts(relative)), expected_size=size)
