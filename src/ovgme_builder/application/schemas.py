"""Package layout catalog; built-in and custom definitions share one model."""

from contextlib import AbstractContextManager
from typing import Protocol

from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schemas import (
    BUILTIN_ID_PREFIX,
    BUILTIN_SCHEMAS,
    PackageSchema,
    SchemaNotFound,
    validate_schema_key,
)


class SchemaRecords(Protocol):
    def list(self) -> tuple[PackageSchema, ...]: ...
    def get(self, schema_id: str, version: int) -> PackageSchema: ...
    def add(self, schema: PackageSchema) -> None: ...


class SchemaRepository(Protocol):
    def schema_transaction(self) -> AbstractContextManager[SchemaRecords]: ...


class SchemaCatalog:
    def __init__(self, repository: SchemaRepository) -> None:
        self._repository = repository

    def list(self) -> tuple[PackageSchema, ...]:
        with self._repository.schema_transaction() as records:
            return (*BUILTIN_SCHEMAS, *records.list())

    def get(self, schema_id: str, version: int) -> PackageSchema:
        validate_schema_key(schema_id, version)
        for schema in BUILTIN_SCHEMAS:
            if (schema.id, schema.version) == (schema_id, version):
                return schema
        if schema_id.startswith(BUILTIN_ID_PREFIX):
            raise SchemaNotFound("Schema version does not exist")
        with self._repository.schema_transaction() as records:
            return records.get(schema_id, version)

    def add(self, schema: PackageSchema) -> None:
        if schema.builtin:
            raise PackageError("Built-in schemas cannot be changed; create a custom copy")
        with self._repository.schema_transaction() as records:
            records.add(schema)
