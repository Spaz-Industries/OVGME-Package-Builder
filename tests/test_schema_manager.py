from dataclasses import replace
from pathlib import Path
from sqlite3 import connect

import pytest
from flask.testing import FlaskClient
from test_web_editor import issue, token

from ovgme_builder import create_app, create_project_service
from ovgme_builder.application.schemas import SchemaCatalog
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schemas import PackageSchema, SchemaConflict, SchemaNotFound
from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository

CUSTOM = PackageSchema("custom-layout", 1, "My Layout", TargetProfile.GENERIC, "Mods")
BUILTIN = "builtin-dcs-aircraft"


def test_version_lifecycle_keeps_identity_and_source(tmp_path: Path) -> None:
    path = tmp_path / "projects.sqlite3"
    catalog = SchemaCatalog(SQLiteProjectRepository(path))
    source = catalog.get(BUILTIN, 1)
    duplicate = catalog.duplicate(BUILTIN, 1, CUSTOM)
    assert duplicate == CUSTOM
    assert catalog.get(BUILTIN, 1) == source
    with pytest.raises(SchemaConflict):
        catalog.create(CUSTOM)
    updated = catalog.edit(replace(CUSTOM, prefix="Mods/aircraft"))
    assert updated.version == 2
    assert catalog.get(CUSTOM.id, 1) == CUSTOM
    with pytest.raises(SchemaConflict):
        catalog.edit(CUSTOM)
    with pytest.raises(PackageError):
        catalog.edit(source)
    with pytest.raises(PackageError):
        catalog.delete(source.id, 1)
    catalog.delete(updated.id, 2)
    with pytest.raises(SchemaNotFound):
        catalog.get(updated.id, 2)
    with pytest.raises(PackageError):
        catalog.add(updated)
    reopened = SchemaCatalog(SQLiteProjectRepository(path))
    assert updated not in reopened.list()
    third = reopened.edit(CUSTOM)
    assert third.version == 3
    reopened.delete(CUSTOM.id, 1)
    reopened.delete(CUSTOM.id, 3)
    with pytest.raises(SchemaConflict):
        reopened.create(CUSTOM)
    with pytest.raises(SchemaNotFound):
        reopened.delete(CUSTOM.id, 1)
    with pytest.raises(SchemaNotFound):
        reopened.duplicate("missing", 1, CUSTOM)


def test_referenced_version_cannot_be_deleted(tmp_path: Path) -> None:
    projects = create_project_service(tmp_path)
    project = projects.create(PackageMetadata("Test", TargetProfile.GENERIC))
    path = tmp_path / "projects.sqlite3"
    catalog = SchemaCatalog(SQLiteProjectRepository(path))
    catalog.create(CUSTOM)
    with connect(path) as database:
        database.execute("PRAGMA foreign_keys = ON")
        database.execute(
            "INSERT INTO project_revision_schemas "
            "(project_id, revision, schema_id, schema_version) VALUES (?, ?, ?, ?)",
            (project.id.hex, project.revision, CUSTOM.id, CUSTOM.version),
        )
    with pytest.raises(SchemaConflict, match="referenced"):
        catalog.delete(CUSTOM.id, 1)
    assert catalog.get(CUSTOM.id, 1) == CUSTOM
    newer = catalog.edit(CUSTOM)
    catalog.delete(newer.id, newer.version)
    assert projects.get(project.id) == project


def test_migration_from_v6_preserves_catalog(tmp_path: Path) -> None:
    path = tmp_path / "projects.sqlite3"
    catalog = SchemaCatalog(SQLiteProjectRepository(path))
    catalog.create(CUSTOM)
    with connect(path) as database:
        database.execute("DROP TABLE project_revision_schemas")
        database.execute("ALTER TABLE package_schemas DROP COLUMN retired")
        database.execute("PRAGMA user_version=6")
    reopened = SchemaCatalog(SQLiteProjectRepository(path))
    assert reopened.get(CUSTOM.id, 1) == CUSTOM
    with connect(path) as database:
        assert database.execute("PRAGMA user_version").fetchone()[0] == 8
    reopened.delete(CUSTOM.id, 1)
    assert CUSTOM not in reopened.list()


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path, "TESTING": True}).test_client()


def test_schema_manager_crud_and_security(client: FlaskClient) -> None:
    csrf = token(client)
    data = {"schema_id": CUSTOM.id, "label": CUSTOM.label, "target": "generic", "prefix": "Mods"}
    assert b"Schema Manager" in client.get("/schemas").data
    assert b"Built-in (read-only)" in client.get("/schemas").data
    assert b"Schema ID" in client.get("/schemas/new").data
    assert client.post("/schemas", data=data).status_code == 403
    assert client.post("/schemas", data={**data, "csrf_token": csrf}).status_code == 409

    def post(action: str, fields: dict[str, str]) -> int:
        return client.post(
            action,
            data={**fields, "csrf_token": csrf, "submission_id": issue(client, csrf, action)},
        ).status_code

    assert post("/schemas", {**data, "prefix": "../unsafe"}) == 400
    assert post("/schemas", data) == 303
    assert post("/schemas", data) == 409
    root = f"/schemas/{CUSTOM.id}/1"
    assert b"Save new version" in client.get(root + "/edit").data
    assert post(root + "/edit", {**data, "prefix": "Mods/aircraft"}) == 303
    assert post(root + "/edit", data) == 409
    assert b"Mods/aircraft" in client.get("/schemas").data
    assert b"Delete schema version" in client.get(root + "/delete").data
    assert client.post(root + "/delete", data={"csrf_token": csrf}).status_code == 400
    assert (
        client.post(root + "/delete", data={"csrf_token": csrf, "confirm": "yes"}).status_code
        == 303
    )
    assert client.get(root + "/edit").status_code == 404
    builtin = f"/schemas/{BUILTIN}/1"
    assert client.get(builtin + "/edit").status_code == 400
    assert client.get(builtin + "/delete").status_code == 400
    assert post(builtin + "/edit", data) == 400
    assert (
        client.post(builtin + "/delete", data={"csrf_token": csrf, "confirm": "yes"}).status_code
        == 400
    )
    assert b"Mods/aircraft" in client.get(builtin + "/duplicate").data
    assert post(builtin + "/duplicate", {**data, "schema_id": "copy-layout"}) == 303
    assert b"copy-layout" in client.get("/schemas").data
    assert post(root + "/duplicate", {**data, "schema_id": "missing-copy"}) == 404
