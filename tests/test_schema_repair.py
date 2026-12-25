"""Schema-backed ZIP repair publishes only the exact reviewed canonical revision."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from sqlite3 import connect
from uuid import UUID
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient
from test_merge import archive, preview_key
from test_repair import mapping, publish, stage
from test_web_editor import token
from werkzeug.test import TestResponse

from ovgme_builder import create_app
from ovgme_builder.application.schemas import SchemaCatalog
from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.schemas import PackageSchema, SchemaConflict
from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository

AIRCRAFT = "builtin-dcs-aircraft:1"
CUSTOM = PackageSchema("custom-plugin", 1, "Custom plugin", TargetProfile.GENERIC, "Plugins")


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path, "TESTING": True}).test_client()


def db_path(client: FlaskClient) -> Path:
    return Path(client.application.config["PROJECT_DATA_ROOT"]) / "projects.sqlite3"


def apply(client: FlaskClient, csrf: str, base: str, key: str | None = None) -> TestResponse:
    return client.post(
        base + "/apply",
        data={
            "csrf_token": csrf,
            "confirm": "yes",
            "preview_key": key or preview_key(client, base),
        },
    )


def test_raw_zip_suggestion_confirmation_export_and_provenance(client: FlaskClient) -> None:
    csrf = token(client)
    original = archive({"F-8E-Crusader/entry.lua": b"payload", "F-8E-Crusader/Textures/": b""})
    source_digest = hashlib.sha256(original.getvalue()).hexdigest()
    base = stage(client, csrf, original)
    assert b"builtin-dcs-aircraft:1" in client.get(base + "/map").data
    mapping(client, csrf, base, "/", target="saved_games", schema=AIRCRAFT)
    unresolved = client.get(base)
    assert b"Mapping needs attention" in unresolved.data
    assert b"/ =&gt; Mods/aircraft" in unresolved.data
    assert b"Create repaired project" not in unresolved.data
    assert b"0 saved" in client.get("/").data
    stale = preview_key(client, base)
    assert b"Use suggested mapping" in client.get(base + "/map").data
    mapping(
        client,
        csrf,
        base,
        "/",
        name="F-8E-Crusader",
        target="saved_games",
        schema=AIRCRAFT,
        layout_rules="/ => Mods/aircraft",
        destination_root="C:/Games/Saved Games/DCS",
    )
    review = client.get(base).data
    assert b"F-8E-Crusader/Mods/aircraft/F-8E-Crusader/entry.lua" in review
    assert b"F-8E-Crusader/entry.lua" in review
    assert b"Moved" in review
    assert apply(client, csrf, base, stale).status_code == 409
    key = preview_key(client, base)
    project = publish(client, csrf, base)
    assert apply(client, csrf, base, key).status_code == 409
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "1"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("F-8E-Crusader/Mods/aircraft/F-8E-Crusader/entry.lua") == b"payload"
        assert "F-8E-Crusader/Mods/aircraft/F-8E-Crusader/Textures/" in zipped.namelist()
        assert "F-8E-Crusader/Mods/" in zipped.namelist()
        assert not any("Mods/aircraft/Mods/aircraft" in name for name in zipped.namelist())
    with connect(db_path(client)) as db:
        row = db.execute(
            "SELECT schema_id, schema_version, revision, provenance FROM project_revision_schemas"
        ).fetchone()
        assert row[:3] == ("builtin-dcs-aircraft", 1, 1)
        data = json.loads(row[3])
        assert data["archive_sha256"] == source_digest
        assert len(data["payload_sha256"]) == 64
        assert data["rules"] == [{"source": "", "destination": "Mods/aircraft"}]
        assert {
            "source": "F-8E-Crusader/entry.lua",
            "destination": "Mods/aircraft/F-8E-Crusader/entry.lua",
            "status": "moved",
            "directory": False,
        } in data["mapping"]
        assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
        assert (
            db.execute("SELECT destination_root FROM projects").fetchone()[0]
            == "C:/Games/Saved Games/DCS"
        )


def test_existing_ovgme_canonical_layout_and_metadata(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(
        client,
        csrf,
        archive(
            {
                "Jet/Mods/aircraft/Jet/entry.lua": b"good",
                "VERSION.txt": b"1.0",
                "README.txt": b"Description",
            }
        ),
    )
    assert b'option value="Jet" selected' in client.get(base + "/map").data
    mapping(client, csrf, base, "Jet", name="Jet", target="saved_games", schema=AIRCRAFT)
    assert b"Unchanged" in client.get(base).data
    project = publish(client, csrf, base)
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "1"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Jet/Mods/aircraft/Jet/entry.lua") == b"good"
        assert not any("Mods/aircraft/Mods" in name for name in zipped.namelist())


def test_mixed_layout_needs_explicit_rules(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(
        client,
        csrf,
        archive(
            {
                "Mods/aircraft/Existing/entry.lua": b"canonical",
                "Bare/entry.lua": b"bare",
            }
        ),
    )
    mapping(
        client,
        csrf,
        base,
        "/",
        target="saved_games",
        schema=AIRCRAFT,
        layout_rules="/ => Mods/aircraft",
    )
    assert b"Conflict" in client.get(base).data
    assert b"Create repaired project" not in client.get(base).data
    mapping(
        client,
        csrf,
        base,
        "/",
        target="saved_games",
        schema=AIRCRAFT,
        layout_rules="Bare => Mods/aircraft/Bare",
    )
    assert b"Recovered/Mods/aircraft/Bare/entry.lua" in client.get(base).data
    assert b"Recovered/Mods/aircraft/Existing/entry.lua" in client.get(base).data
    publish(client, csrf, base)


@pytest.mark.parametrize(
    "fields,status",
    [
        ({"schema": AIRCRAFT, "target": "generic"}, 400),
        ({"schema": "bad"}, 400),
        ({"schema": "missing:1"}, 404),
        ({"schema": AIRCRAFT, "target": "saved_games", "layout_rules": "bad"}, 400),
        ({"layout_rules": "/ => Mods"}, 400),
    ],
)
def test_invalid_schema_requests(client: FlaskClient, fields: dict[str, str], status: int) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"file": b"data"}))
    response = client.post(
        base + "/map",
        data={
            "csrf_token": csrf,
            "source": "/",
            "name": "Mod",
            "target": "generic",
            **fields,
        },
    )
    assert response.status_code == status
    assert b"0 saved" in client.get("/").data


@pytest.mark.parametrize("changed_size", [True, False])
def test_changed_staged_source_rejected(client: FlaskClient, changed_size: bool) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"Jet/entry.lua": b"original"}))
    mapping(
        client,
        csrf,
        base,
        "/",
        target="saved_games",
        schema=AIRCRAFT,
        layout_rules="/ => Mods/aircraft",
    )
    sessions = client.application.extensions["ovgme_repair_sessions"]
    staged = sessions.inspect(csrf, UUID(int=0), "test")
    (staged.root / "Jet" / "entry.lua").write_bytes(b"changed!" if not changed_size else b"x")
    response = apply(client, csrf, base)
    assert response.status_code == 400
    assert b"changed" in response.data
    assert b"0 saved" in client.get("/").data


def test_custom_schema_reference_prevents_retirement_and_preserves_v7_migration(
    client: FlaskClient,
) -> None:
    catalog = SchemaCatalog(SQLiteProjectRepository(db_path(client)))
    catalog.create(CUSTOM)
    csrf = token(client)
    base = stage(client, csrf, archive({"plugin.dll": b"plugin"}))
    mapping(client, csrf, base, "/", schema="custom-plugin:1", layout_rules="/ => Plugins")
    publish(client, csrf, base)
    with pytest.raises(SchemaConflict, match="referenced"):
        catalog.delete(CUSTOM.id, 1)
    with connect(db_path(client)) as db:
        db.execute("ALTER TABLE project_revision_schemas DROP COLUMN provenance")
        db.execute("PRAGMA user_version=7")
    repo = SQLiteProjectRepository(db_path(client))
    with repo.transaction() as records:
        assert len(records.list()) == 1
    with connect(db_path(client)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 8
        assert db.execute(
            "SELECT schema_id, provenance FROM project_revision_schemas"
        ).fetchone() == (
            CUSTOM.id,
            None,
        )


def test_retired_schema_after_preview_rolls_back_publication(client: FlaskClient) -> None:
    catalog = SchemaCatalog(SQLiteProjectRepository(db_path(client)))
    catalog.create(CUSTOM)
    csrf = token(client)
    base = stage(client, csrf, archive({"plugin.dll": b"plugin"}))
    mapping(client, csrf, base, "/", schema="custom-plugin:1", layout_rules="/ => Plugins")
    catalog.delete(CUSTOM.id, 1)
    assert apply(client, csrf, base).status_code == 404
    assert b"0 saved" in client.get("/").data
    assert not list((db_path(client).parent / "payloads").iterdir())


def test_unresolved_preview_cannot_be_applied(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"file": b"x"}))
    mapping(client, csrf, base, "/", target="saved_games", schema=AIRCRAFT)
    assert apply(client, csrf, base).status_code == 400
    assert b"0 saved" in client.get("/").data


def test_schema_stage_cancel(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"file": b"x"}))
    mapping(
        client,
        csrf,
        base,
        "/",
        target="saved_games",
        schema=AIRCRAFT,
        layout_rules="/ => Mods/aircraft/Jet",
    )
    assert client.post(base + "/cancel", data={"csrf_token": csrf}).status_code == 303
    assert b"0 saved" in client.get("/").data
