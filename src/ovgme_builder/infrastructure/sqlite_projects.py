"""SQLite project records with versioned schema and cross-process transactions."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from uuid import UUID

from ovgme_builder.domain.deployment import Deployment, DeploymentState, InstalledFile
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import (
    DestinationDetails,
    Project,
    ProjectNotFound,
    RevisionConflict,
)
from ovgme_builder.domain.schemas import BUILTIN_SCHEMAS, PackageSchema, SchemaConflict
from ovgme_builder.domain.templates import PackageTemplate, TemplateNotFound, TemplateSummary
from ovgme_builder.infrastructure.filesystem import directory_chain, safe_stat
from ovgme_builder.infrastructure.sqlite_schemas import (
    SQLiteSchemaRecords,
    add_schema_lifecycle,
    create_schemas,
)

_SCHEMA_VERSION = 8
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


_REVISION_COLUMNS = (
    "id, name, target, version, description, author, created_at, updated_at, "
    "revision, payload_id, destination_name, destination_root"
)


def _create_revisions(connection: sqlite3.Connection) -> None:
    connection.execute(f"""CREATE TABLE project_revisions (
        id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        target TEXT NOT NULL CHECK (target IN ({_TARGET_VALUES})),
        version TEXT, description TEXT, author TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK (revision >= 1),
        payload_id TEXT NOT NULL,
        destination_name TEXT, destination_root TEXT,
        PRIMARY KEY (id, revision)
    )""")
    connection.execute(
        f"INSERT INTO project_revisions ({_REVISION_COLUMNS}) "
        f"SELECT {_REVISION_COLUMNS} FROM projects"
    )


def _create_templates(connection: sqlite3.Connection) -> None:
    connection.execute(f"""CREATE TABLE package_templates (
        id TEXT PRIMARY KEY NOT NULL,
        label TEXT NOT NULL,
        name TEXT NOT NULL,
        target TEXT NOT NULL CHECK (target IN ({_TARGET_VALUES})),
        version TEXT, description TEXT, author TEXT,
        folders TEXT NOT NULL,
        folder_count INTEGER NOT NULL CHECK (folder_count >= 0),
        created_at TEXT NOT NULL
    )""")


def _create_workspace(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.execute("""CREATE TABLE deployments (
        project_id TEXT PRIMARY KEY REFERENCES projects(id),
        id TEXT NOT NULL UNIQUE,
        revision INTEGER NOT NULL,
        version TEXT,
        root TEXT NOT NULL,
        started_at TEXT NOT NULL,
        state TEXT NOT NULL,
        manifest TEXT NOT NULL
    )""")


def _deployment(row: sqlite3.Row) -> Deployment:
    manifest = json.loads(row["manifest"])
    return Deployment(
        UUID(row["id"]),
        UUID(row["project_id"]),
        row["revision"],
        row["version"],
        row["root"],
        tuple(manifest["root_identity"]),
        datetime.fromisoformat(row["started_at"]),
        DeploymentState(row["state"]),
        tuple(InstalledFile(**file) for file in manifest["files"]),
        tuple(manifest["created_dirs"]),
    )


def _metadata(row: sqlite3.Row) -> PackageMetadata:
    return PackageMetadata(
        row["name"], TargetProfile(row["target"]), row["version"], row["description"], row["author"]
    )


def _from_row(row: sqlite3.Row) -> Project:
    return Project(
        UUID(row["id"]),
        _metadata(row),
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

    def revisions(self, project_id: UUID, offset: int, limit: int) -> tuple[Project, ...]:
        rows = self._db.execute(
            "SELECT * FROM project_revisions WHERE id=? ORDER BY revision DESC LIMIT ? OFFSET ?",
            (project_id.hex, limit, offset),
        )
        return tuple(_from_row(row) for row in rows)

    def revision(self, project_id: UUID, revision: int) -> Project:
        if not 1 <= revision <= 2**63 - 1:
            raise ProjectNotFound("Package revision does not exist")
        row = self._db.execute(
            "SELECT * FROM project_revisions WHERE id=? AND revision=?",
            (project_id.hex, revision),
        ).fetchone()
        if row is None:
            raise ProjectNotFound("Package revision does not exist")
        return _from_row(row)

    def live_payload_ids(self) -> set[UUID]:
        rows = self._db.execute(
            "SELECT payload_id FROM projects UNION SELECT payload_id FROM project_revisions"
        )
        return {UUID(row[0]) for row in rows}

    def _record_revision(self, project: Project) -> None:
        self._db.execute(
            "INSERT INTO project_revisions "
            "(name, target, version, description, author, created_at, updated_at, revision, "
            "payload_id, destination_name, destination_root, id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*_values(project), project.id.hex),
        )

    def insert(self, project: Project) -> None:
        self._db.execute(
            "INSERT INTO projects "
            "(name, target, version, description, author, created_at, updated_at, revision, "
            "payload_id, destination_name, destination_root, id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*_values(project), project.id.hex),
        )

        self._record_revision(project)

    def _schema_definition(self, schema_id: str, version: int) -> PackageSchema:
        for schema in BUILTIN_SCHEMAS:
            if (schema.id, schema.version) == (schema_id, version):
                return schema
        return SQLiteSchemaRecords(self._db).get(schema_id, version)

    def schema_for(self, project: Project) -> PackageSchema | None:
        row = self._db.execute(
            "SELECT schema_id, schema_version FROM project_revision_schemas "
            "WHERE project_id=? AND revision=?",
            (project.id.hex, project.revision),
        ).fetchone()
        if row is None:
            return None
        return self._schema_definition(row["schema_id"], row["schema_version"])

    def inherit_schema(self, source: Project, destination: Project) -> None:
        # Preserve the original mapping provenance, not a claim about subsequent edits.
        self._db.execute(
            "INSERT INTO project_revision_schemas "
            "(project_id, revision, schema_id, schema_version, provenance) "
            "SELECT ?, ?, schema_id, schema_version, provenance FROM project_revision_schemas "
            "WHERE project_id=? AND revision=?",
            (destination.id.hex, destination.revision, source.id.hex, source.revision),
        )

    def has_deployment(self, project_id: UUID) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM deployments WHERE project_id=?", (project_id.hex,)
            ).fetchone()
            is not None
        )

    def record_schema(
        self, project: Project, schema: PackageSchema, provenance: dict[str, object]
    ) -> None:
        # Validate the pinned definition in the same IMMEDIATE transaction as publication.
        if self._schema_definition(schema.id, schema.version) != schema:
            raise SchemaConflict("Schema definition changed; start a new review")
        self._db.execute(
            "INSERT INTO project_revision_schemas "
            "(project_id, revision, schema_id, schema_version, provenance) VALUES (?, ?, ?, ?, ?)",
            (project.id.hex, project.revision, schema.id, schema.version, json.dumps(provenance)),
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

        self._record_revision(project)

    def list_templates(self, offset: int, limit: int) -> tuple[TemplateSummary, ...]:
        rows = self._db.execute(
            "SELECT id,label,name,target,version,folder_count,created_at FROM package_templates "
            "ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return tuple(
            TemplateSummary(
                UUID(row["id"]),
                row["label"],
                row["name"],
                TargetProfile(row["target"]),
                row["version"],
                row["folder_count"],
                datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        )

    def template(self, template_id: UUID) -> PackageTemplate:
        row = self._db.execute(
            "SELECT * FROM package_templates WHERE id=?", (template_id.hex,)
        ).fetchone()
        if row is None:
            raise TemplateNotFound("Template does not exist")
        try:
            folders = json.loads(row["folders"])
        except (ValueError, TypeError) as error:
            raise PackageError("Invalid saved template folder data") from error
        if not isinstance(folders, list) or not all(isinstance(path, str) for path in folders):
            raise PackageError("Invalid saved template folder data")
        if len(folders) != row["folder_count"]:
            raise PackageError("Invalid saved template folder count")
        return PackageTemplate(
            UUID(row["id"]),
            row["label"],
            _metadata(row),
            tuple(folders),
            datetime.fromisoformat(row["created_at"]),
        )

    def insert_template(self, template: PackageTemplate) -> None:
        metadata = template.metadata
        self._db.execute(
            "INSERT INTO package_templates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                template.id.hex,
                template.label,
                metadata.name,
                metadata.target.value,
                metadata.version,
                metadata.description,
                metadata.author,
                json.dumps(template.folders),
                len(template.folders),
                template.created_at.isoformat(),
            ),
        )

    def delete_template(self, template_id: UUID) -> None:
        result = self._db.execute("DELETE FROM package_templates WHERE id=?", (template_id.hex,))
        if result.rowcount != 1:
            raise TemplateNotFound("Template does not exist")

    def list_deployments(self) -> tuple[Deployment, ...]:
        return tuple(_deployment(row) for row in self._db.execute("SELECT * FROM deployments"))

    def add_deployment(self, item: Deployment) -> None:
        self._db.execute(
            "INSERT INTO deployments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item.project_id.hex,
                item.id.hex,
                item.revision,
                item.version,
                item.root,
                item.started_at.isoformat(),
                item.state.value,
                json.dumps(
                    {
                        "files": [asdict(file) for file in item.files],
                        "created_dirs": item.created_dirs,
                        "root_identity": item.root_identity,
                    }
                ),
            ),
        )

    def deployment_state(self, item: Deployment, state: DeploymentState) -> None:
        self._db.execute("UPDATE deployments SET state=? WHERE id=?", (state.value, item.id.hex))

    def delete_deployment(self, item: Deployment) -> None:
        self._db.execute("DELETE FROM deployments WHERE id=?", (item.id.hex,))

    def setting(self, key: str) -> str:
        row = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return "" if row is None else str(row["value"])

    def set_setting(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) "
            "DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def delete(self, project_id: UUID, expected_revision: int) -> None:
        if self._db.execute(
            "SELECT 1 FROM deployments WHERE project_id=?", (project_id.hex,)
        ).fetchone():
            raise PackageError("Remove the deployed mod before deleting its project.")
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
                _create_workspace(connection)
                _create_revisions(connection)
            elif version in (1, 2, 3):
                if version == 1:
                    _migrate_v1(connection)
                if version in (1, 2):
                    _create_workspace(connection)
                _create_revisions(connection)
            elif version not in (4, 5, 6, 7, _SCHEMA_VERSION):
                raise PackageError(f"Unsupported project database schema version: {version}")
            if version < 5:
                _create_templates(connection)
            if version < 6:
                create_schemas(connection)
            if version < 7:
                add_schema_lifecycle(connection)
            if version < _SCHEMA_VERSION:
                connection.execute(
                    "ALTER TABLE project_revision_schemas ADD COLUMN provenance TEXT"
                )
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        directory_chain(self._path.parent)
        if self._path.exists() or self._path.is_symlink():
            if safe_stat(self._path)[0]:
                raise PackageError("Project database must be a regular file")
        with closing(sqlite3.connect(self._path, timeout=30)) as connection, connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    @contextmanager
    def transaction(self) -> Iterator[SQLiteProjectRecords]:
        with self._connection() as connection:
            yield SQLiteProjectRecords(connection)

    @contextmanager
    def schema_transaction(self) -> Iterator[SQLiteSchemaRecords]:
        with self._connection() as connection:
            yield SQLiteSchemaRecords(connection)
