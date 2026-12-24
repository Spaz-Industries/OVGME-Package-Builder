"""Package layout catalog; built-in and custom definitions share one model."""

from contextlib import AbstractContextManager
from dataclasses import replace
from typing import Protocol

from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schemas import (
    BUILTIN_ID_PREFIX,
    BUILTIN_SCHEMAS,
    PackageSchema,
    SchemaConflict,
    SchemaNotFound,
    validate_schema_key,
)


class SchemaRecords(Protocol):
    def list(self) -> tuple[PackageSchema, ...]: ...
    def get(self, schema_id: str, version: int) -> PackageSchema: ...
    def add(self, schema: PackageSchema) -> None: ...
    def latest(self, schema_id: str, *, active_only: bool = False) -> int: ...
    def retire(self, schema_id: str, version: int) -> None: ...


class SchemaRepository(Protocol):
    def schema_transaction(self) -> AbstractContextManager[SchemaRecords]: ...


class SchemaCatalog:
    def __init__(self, repository: SchemaRepository) -> None:
        self._repository = repository

    def list(self) -> tuple[PackageSchema, ...]:
        with self._repository.schema_transaction() as records:
            return (*BUILTIN_SCHEMAS, *records.list())

    def get(self, schema_id: str, version: int) -> PackageSchema:
        with self._repository.schema_transaction() as records:
            return self._lookup(records, schema_id, version)

    @staticmethod
    def _lookup(records: SchemaRecords, schema_id: str, version: int) -> PackageSchema:
        validate_schema_key(schema_id, version)
        for schema in BUILTIN_SCHEMAS:
            if (schema.id, schema.version) == (schema_id, version):
                return schema
        if schema_id.startswith(BUILTIN_ID_PREFIX):
            raise SchemaNotFound("Schema version does not exist")
        return records.get(schema_id, version)

    def add(self, schema: PackageSchema) -> None:
        if schema.builtin:
            raise PackageError("Built-in schemas cannot be changed; create a custom copy")
        with self._repository.schema_transaction() as records:
            records.add(schema)

    @staticmethod
    def _create(records: SchemaRecords, schema: PackageSchema) -> PackageSchema:
        if schema.builtin or schema.version != 1:
            raise PackageError("New custom schemas must use an unreserved ID and version 1")
        if records.latest(schema.id):
            raise SchemaConflict("Schema ID has already been used; choose a new ID")
        records.add(schema)
        return schema

    def create(self, schema: PackageSchema) -> PackageSchema:
        with self._repository.schema_transaction() as records:
            return self._create(records, schema)

    def duplicate(
        self, source_id: str, source_version: int, schema: PackageSchema
    ) -> PackageSchema:
        with self._repository.schema_transaction() as records:
            self._lookup(records, source_id, source_version)
            return self._create(records, schema)

    def edit(self, schema: PackageSchema) -> PackageSchema:
        if schema.builtin:
            raise PackageError("Built-in schemas are read-only; create a custom copy")
        with self._repository.schema_transaction() as records:
            records.get(schema.id, schema.version)
            if records.latest(schema.id, active_only=True) != schema.version:
                raise SchemaConflict("A newer schema version exists; reload the manager")
            updated = replace(schema, version=records.latest(schema.id) + 1)
            records.add(updated)
            return updated

    def delete(self, schema_id: str, version: int) -> None:
        validate_schema_key(schema_id, version)
        if schema_id.startswith(BUILTIN_ID_PREFIX):
            raise PackageError("Built-in schemas cannot be deleted")
        with self._repository.schema_transaction() as records:
            records.retire(schema_id, version)
