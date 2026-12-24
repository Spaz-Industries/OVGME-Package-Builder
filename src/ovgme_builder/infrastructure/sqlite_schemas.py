"""Immutable custom schema revisions stored in the existing project database."""

import sqlite3

from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schemas import BUILTIN_ID_PREFIX, PackageSchema, SchemaNotFound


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


def _schema(row: sqlite3.Row) -> PackageSchema:
    return PackageSchema(
        row["id"], row["version"], row["label"], TargetProfile(row["target"]), row["prefix"]
    )


class SQLiteSchemaRecords:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def list(self) -> tuple[PackageSchema, ...]:
        return tuple(
            _schema(row) for row in self._db.execute(
                "SELECT * FROM package_schemas ORDER BY id, version"
            )
        )

    def get(self, schema_id: str, version: int) -> PackageSchema:
        row = self._db.execute(
            "SELECT * FROM package_schemas WHERE id=? AND version=?", (schema_id, version)
        ).fetchone()
        if row is None:
            raise SchemaNotFound("Schema version does not exist")
        return _schema(row)

    def add(self, schema: PackageSchema) -> None:
        result = self._db.execute(
            "INSERT INTO package_schemas VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(id, version) DO NOTHING",
            (schema.id, schema.version, schema.label, schema.target.value, schema.prefix),
        )
        if result.rowcount != 1:
            raise PackageError("Schema version already exists")
