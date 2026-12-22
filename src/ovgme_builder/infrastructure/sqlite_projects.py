"""SQLite project records with versioned schema and cross-process transactions."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID

from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import (
    DestinationDetails,
    Project,
    ProjectNotFound,
    RevisionConflict,
)
from ovgme_builder.infrastructure.filesystem import directory_chain, safe_stat

_SCHEMA_VERSION = 2
_TARGET_VALUES = ", ".join(f"'{profile.value}'" for profile in TargetProfile)
_CREATE_PROJECTS = f"""
CREATE TABLE projects (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    target TEXT NOT NULL CHECK (target IN ({_TARGET_VALUES})),
    version TEXT,
    description TEXT,
    author TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    payload_id TEXT NOT NULL UNIQUE,
    destination_name TEXT,
    destination_root TEXT
)
"""


def _from_row(row: sqlite3.Row) -> Project:
    return Project(
        UUID(row["id"]),
        PackageMetadata(
            row["name"],
            TargetProfile(row["target"]),
            row["version"],
            row["description"],
            row["author"],
        ),
        datetime.fromisoformat(row["created_at"]),
        datetime.fromisoformat(row["updated_at"]),
        row["revision"],
        UUID(row["payload_id"]),
        DestinationDetails(row["destination_name"], row["destination_root"]),
    )


def _values(project: Project) -> tuple[str | int | None, ...]:
    metadata = project.metadata
    return (
        metadata.name,
        metadata.target.value,
        metadata.version,
        metadata.description,
        metadata.author,
        project.created_at.isoformat(),
        project.updated_at.isoformat(),
        project.revision,
        project.payload_id.hex,
        project.destination.name,
        project.destination.root,
    )


def _migrate_v1(connection: sqlite3.Connection) -> None:
    """Rebuild the old constrained table inside the existing IMMEDIATE transaction."""
    connection.execute("ALTER TABLE projects RENAME TO projects_v1")
    connection.execute(_CREATE_PROJECTS)
    columns = (
        "id, name, target, version, description, author, created_at, updated_at, "
        "revision, payload_id"
    )
    connection.execute(f"INSERT INTO projects ({columns}) SELECT {columns} FROM projects_v1")
    connection.execute("DROP TABLE projects_v1")


class SQLiteProjectRecords:
    """Records valid only inside a repository transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def list(self) -> tuple[Project, ...]:
        rows = self._db.execute("SELECT * FROM projects ORDER BY updated_at DESC, id")
        return tuple(_from_row(row) for row in rows)

    def get(self, project_id: UUID) -> Project:
        row = self._db.execute("SELECT * FROM projects WHERE id = ?", (project_id.hex,)).fetchone()
        if row is None:
            raise ProjectNotFound("Project does not exist")
        return _from_row(row)

    def insert(self, project: Project) -> None:
        self._db.execute(
            "INSERT INTO projects "
            "(name, target, version, description, author, created_at, updated_at, revision, "
            "payload_id, destination_name, destination_root, id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*_values(project), project.id.hex),
        )

    def update(self, project: Project, expected_revision: int) -> None:
        result = self._db.execute(
            "UPDATE projects SET name=?, target=?, version=?, description=?, author=?, "
            "created_at=?, updated_at=?, revision=?, payload_id=?, destination_name=?, "
            "destination_root=? WHERE id=? AND revision=?",
            (*_values(project), project.id.hex, expected_revision),
        )
        if result.rowcount != 1:
            raise RevisionConflict("Project has changed; reload before editing")

    def delete(self, project_id: UUID, expected_revision: int) -> None:
        result = self._db.execute(
            "DELETE FROM projects WHERE id=? AND revision=?", (project_id.hex, expected_revision)
        )
        if result.rowcount != 1:
            raise RevisionConflict("Project has changed; reload before editing")


class SQLiteProjectRepository:
    """Serialize snapshot access and publication with BEGIN IMMEDIATE."""

    def __init__(self, path: Path) -> None:
        self._path = path.absolute()
        directory_chain(self._path.parent, create=True)
        with self._connection() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                connection.execute(_CREATE_PROJECTS)
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            elif version == 1:
                _migrate_v1(connection)
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            elif version != _SCHEMA_VERSION:
                raise PackageError(f"Unsupported project database schema version: {version}")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        directory_chain(self._path.parent)
        if self._path.exists() or self._path.is_symlink():
            if safe_stat(self._path)[0]:
                raise PackageError("Project database must be a regular file")
        with closing(sqlite3.connect(self._path, timeout=30)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    @contextmanager
    def transaction(self) -> Iterator[SQLiteProjectRecords]:
        with self._connection() as connection:
            yield SQLiteProjectRecords(connection)
