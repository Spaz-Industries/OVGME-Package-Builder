"""Per-user desktop state and explicit adoption of an existing workspace."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from filelock import FileLock, Timeout

from ovgme_builder.branding import APP_NAME
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.filesystem import directory_chain, safe_stat
from ovgme_builder.infrastructure.local_paths import directory, overlaps
from ovgme_builder.infrastructure.project_storage import FileProjectStorage

# Compatibility: preserve settings, logs, the single-instance lock and project data.
APP_DIRECTORY = "OVGME Package Builder"
DATABASE = "projects.sqlite3"


def desktop_state_root() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_DIRECTORY


@contextmanager
def single_instance(state: Path) -> Iterator[None]:
    directory_chain(state, create=True)
    lock = state / "desktop.lock"
    if lock.exists() or lock.is_symlink():
        safe_stat(lock)
    try:
        with FileLock(str(lock), timeout=0):
            yield
    except Timeout as error:
        raise PackageError(f"{APP_NAME} is already running. Close it first.") from error


@dataclass(frozen=True)
class Workspace:
    root: Path
    preferred_port: int = 0


def _validate_existing(root: Path) -> Path:
    root = directory(str(root))
    database = root / DATABASE
    try:
        is_directory, _ = safe_stat(database)
    except OSError as error:
        raise PackageError(
            "Select an existing project workspace containing projects.sqlite3."
        ) from error
    if is_directory:
        raise PackageError("The selected workspace database is not a regular file.")
    # Do not silently create a missing payload or deployment backup directory.
    try:
        directory_chain(root / "payloads")
        storage = FileProjectStorage(root / "payloads")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
            for (identity,) in connection.execute("SELECT payload_id FROM projects"):
                storage.path(UUID(identity))
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deployments'"
            ).fetchone():
                for (identity,) in connection.execute("SELECT id FROM deployments"):
                    stage = root / "deployments" / UUID(identity).hex
                    directory_chain(stage / "new")
                    directory_chain(stage / "original")
    except (OSError, sqlite3.Error, ValueError) as error:
        raise PackageError(
            "Workspace is incomplete or unreadable; restore its full backup."
        ) from error
    return root


def _read_settings(path: Path) -> Workspace:
    if safe_stat(path)[0]:
        raise PackageError("Desktop workspace settings must be a regular file.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        root = data["root"]
        port = data.get("port", 0)
        if not isinstance(root, str) or type(port) is not int or not 0 <= port <= 65535:
            raise ValueError
    except (ValueError, TypeError, KeyError, OSError) as error:
        raise PackageError(
            "Desktop workspace settings are invalid; restore the workspace first."
        ) from error
    return Workspace(_validate_existing(Path(root)), port)


def select_workspace(state: Path, adopt: Path | None = None) -> Workspace:
    """Reuse existing files in place; never silently switch away from tracked deployments."""
    settings = state / "workspace.json"
    default = state / "projects"
    if settings.exists() or settings.is_symlink():
        selected = _read_settings(settings)
        if adopt is not None and _validate_existing(adopt) != selected.root:
            raise PackageError(
                "A workspace is already configured. Do not switch away from its backups."
            )
        return selected
    if adopt is not None:
        selected_root = _validate_existing(adopt)
        if selected_root != default and (
            (default / DATABASE).exists() or overlaps(state, selected_root)
        ):
            raise PackageError(
                "Cannot adopt over an existing workspace or overlap desktop settings."
            )
        return Workspace(selected_root)
    directory_chain(default, create=True)
    if (default / DATABASE).exists():
        _validate_existing(default)
    return Workspace(default)


def save_workspace(state: Path, workspace: Workspace) -> None:
    """Atomic pointer only; payloads, database and original backups are never moved."""
    path = state / "workspace.json"
    if path.exists() or path.is_symlink():
        safe_stat(path)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=state, prefix=".workspace-", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump({"root": str(workspace.root), "port": workspace.preferred_port}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
