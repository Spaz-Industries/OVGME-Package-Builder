"""Immutable custom schema revisions stored in the existing project database."""

import sqlite3

from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schemas import (
    BUILTIN_ID_PREFIX,
    PackageSchema,
    SchemaConflict,
    SchemaNotFound,
)


def create_schemas(connection: sqlite3.Connection) -> None:
    targets = ", ".join(f"'{profile.value}'" for profile in TargetProfile)
    connection.execute(f"""CREATE TABLE package_schemas (
        id TEXT NOT NULL CHECK (substr(id, 1, {len(BUILTIN_ID_PREFIX)}) <> '{BUILTIN_ID_PREFIX}'),
        version INTEGER NOT NULL CHECK (version >= 1),
        label TEXT NOT NULL,
        target TEXT NOT NULL CHECK (target IN ({targets})),
        prefix TEXT NOT NULL,
        PRIMARY KEY (id, version)
    )""")


def add_schema_lifecycle(connection: sqlite3.Connection) -> None:
    """Keep retired identities reserved and prepare revision provenance for Phase 3."""
    connection.execute(
        "ALTER TABLE package_schemas ADD COLUMN retired INTEGER NOT NULL DEFAULT 0 "
        "CHECK (retired IN (0, 1))"
    )
    connection.execute("""CREATE TABLE project_revision_schemas (
        project_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        schema_id TEXT NOT NULL,
        schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
        PRIMARY KEY (project_id, revision),
        FOREIGN KEY (project_id, revision) REFERENCES project_revisions(id, revision)
            ON DELETE CASCADE
    )""")
    connection.execute(
        "CREATE INDEX revision_schema_lookup ON project_revision_schemas(schema_id, schema_version)"
    )


def _schema(row: sqlite3.Row) -> PackageSchema:
    return PackageSchema(
        row["id"], row["version"], row["label"], TargetProfile(row["target"]), row["prefix"]
    )


class SQLiteSchemaRecords:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def list(self) -> tuple[PackageSchema, ...]:
        return tuple(
            _schema(row)
            for row in self._db.execute(
                "SELECT * FROM package_schemas WHERE retired=0 ORDER BY id, version"
            )
        )

    def get(self, schema_id: str, version: int) -> PackageSchema:
        row = self._db.execute(
            "SELECT * FROM package_schemas WHERE id=? AND version=? AND retired=0",
            (schema_id, version),
        ).fetchone()
        if row is None:
            raise SchemaNotFound("Schema version does not exist")
        return _schema(row)

    def add(self, schema: PackageSchema) -> None:
        result = self._db.execute(
            "INSERT INTO package_schemas (id, version, label, target, prefix) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(id, version) DO NOTHING",
            (schema.id, schema.version, schema.label, schema.target.value, schema.prefix),
        )
        if result.rowcount != 1:
            raise PackageError("Schema version already exists")

    def latest(self, schema_id: str, *, active_only: bool = False) -> int:
        row = self._db.execute(
            "SELECT COALESCE(MAX(version), 0) FROM package_schemas "
            "WHERE id=? AND (retired=0 OR ?=0)",
            (schema_id, active_only),
        ).fetchone()
        return int(row[0])

    def retire(self, schema_id: str, version: int) -> None:
        self.get(schema_id, version)
        if (
            self._db.execute(
                "SELECT 1 FROM project_revision_schemas "
                "WHERE schema_id=? AND schema_version=? LIMIT 1",
                (schema_id, version),
            ).fetchone()
            is not None
        ):
            raise SchemaConflict("Schema version is referenced by a project revision")
        self._db.execute(
            "UPDATE package_schemas SET retired=1 WHERE id=? AND version=?",
            (schema_id, version),
        )
