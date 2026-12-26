"""Pinned schema validation, editor review and canonical deployment end-to-end."""

import re
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from sqlite3 import connect
from typing import cast
from uuid import UUID
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient
from test_merge import archive, preview_key
from test_repair import mapping, publish, stage
from test_web_editor import new_project, token

from ovgme_builder import create_app
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails
from ovgme_builder.domain.schemas import BUILTIN_SCHEMAS
from ovgme_builder.infrastructure.project_storage import FileProjectStorage

SCHEMA = next(s for s in BUILTIN_SCHEMAS if s.id == "builtin-dcs-aircraft")
KEY = "builtin-dcs-aircraft:1"
PREFIX = "Mods/aircraft/Jet"
META = PackageMetadata("Jet", TargetProfile.SAVED_GAMES)


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True}).test_client()


def service(client: FlaskClient) -> ProjectService:
    return cast(ProjectService, client.application.extensions["ovgme_projects"])


def deployments(client: FlaskClient) -> DeploymentService:
    return cast(DeploymentService, client.application.extensions["ovgme_deployments"])


def private(client: FlaskClient) -> Path:
    return Path(client.application.config["PROJECT_DATA_ROOT"])


def project_id(url: str) -> UUID:
    return UUID(url.rsplit("/", 1)[1])


def import_jet(client: FlaskClient, csrf: str, root: Path | None = None) -> str:
    base = stage(client, csrf, archive({"Jet/entry.lua": b"original"}))
    mapping(
        client,
        csrf,
        base,
        "/",
        name="Jet",
        target="saved_games",
        schema=KEY,
        layout_rules="/ => Mods/aircraft",
        destination_root=str(root) if root else "",
    )
    return publish(client, csrf, base)


def layout_data(csrf: str, revision: int, rules: str = "") -> dict[str, str]:
    return {"csrf_token": csrf, "revision": str(revision), "schema": KEY, "layout_rules": rules}


def review_token(html: bytes) -> str:
    match = re.search(rb'name="review_token" value="([^"]+)"', html)
    assert match
    return match.group(1).decode()


def test_schema_bound_edits_duplicate_restore_and_provenance(client: FlaskClient) -> None:
    csrf = token(client)
    url = import_jet(client, csrf)
    pid = project_id(url)
    projects = service(client)
    assert projects.schema(pid) == SCHEMA
    assert b"Review layout" in client.get(url).data
    assert b"DCS Aircraft (Saved Games)" in client.get(url).data
    with pytest.raises(PackageError, match="outside"):
        projects.add_file(pid, 1, "wrong.lua", BytesIO(b"x"), 1)
    with pytest.raises(PackageError, match="outside"):
        projects.rename_entry(pid, 1, "Mods", "Wrong")
    with pytest.raises(PackageError, match="profile"):
        projects.update(pid, 1, replace(META, target=TargetProfile.GENERIC))
    assert projects.get(pid).revision == 1
    edited = projects.add_file(pid, 1, PREFIX + "/new.lua", BytesIO(b"new"), 3)
    assert edited.revision == 2 and projects.schema(pid) == SCHEMA
    props = projects.update(pid, 2, replace(META, version="2"))
    assert props.revision == 3 and projects.schema(pid) == SCHEMA
    duplicate = projects.duplicate(pid, 3)
    assert projects.schema(duplicate.id) == SCHEMA
    restored = projects.restore_revision(pid, 3, 1)
    assert restored.revision == 4 and projects.schema(pid) == SCHEMA
    assert not any(e.path.endswith("new.lua") for e in projects.entries(pid))
    assert b"DCS Aircraft (Saved Games)" in client.get(url + "/history").data
    with connect(private(client) / "projects.sqlite3") as db:
        rows = db.execute(
            "SELECT schema_id, schema_version, provenance FROM project_revision_schemas"
        ).fetchall()
    assert len(rows) == 5 and len(set(rows)) == 1
    # An empty schema-bound draft is editable but still not exportable.
    projects.delete_entry(pid, 4, "Mods")
    assert projects.schema(pid) == SCHEMA
    assert projects.view(pid).plan is None
    projects.create_folder(pid, 5, "Mods")
    assert projects.get(pid).revision == 6


def test_editor_schema_review_corrects_paths_and_preserves_unassigned_history(
    client: FlaskClient,
) -> None:
    csrf = token(client)
    url = new_project(client, csrf, "Jet")
    pid = project_id(url)
    projects = service(client)
    projects.add_file(pid, 1, "Jet/entry.lua", BytesIO(b"x"), 1)
    assert client.get(url + "/layout").status_code == 200
    preview = client.post(url + "/layout/preview", data=layout_data(csrf, 2))
    assert b"Mapping needs attention" in preview.data
    assert b"Apply reviewed layout" not in preview.data
    assert b"Use suggested mapping" in preview.data
    data = layout_data(csrf, 2, "/ => Mods/aircraft")
    preview = client.post(url + "/layout/preview", data=data)
    assert b"Jet/Mods/aircraft/Jet/entry.lua" in preview.data
    signed = review_token(preview.data)
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "review_token": signed},
        ).status_code
        == 400
    )
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "confirm": "yes", "review_token": "tampered"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            url + "/layout/apply",
            data={
                **data,
                "layout_rules": "/ => Mods/aircraft/Other",
                "confirm": "yes",
                "review_token": signed,
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "confirm": "yes", "review_token": signed},
        ).status_code
        == 303
    )
    assert projects.schema(pid) == SCHEMA and projects.get(pid).revision == 3
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "confirm": "yes", "review_token": signed},
        ).status_code
        == 409
    )
    projects.restore_revision(pid, 3, 2)
    assert projects.schema(pid) is None
    assert projects.entries(pid)[-1].path == "Jet/entry.lua"
    projects.restore_revision(pid, 4, 3)
    assert projects.schema(pid) == SCHEMA


def test_assign_schema_to_empty_draft_then_upload(client: FlaskClient) -> None:
    csrf = token(client)
    url = new_project(client, csrf, "Jet")
    pid = project_id(url)
    data = layout_data(csrf, 1)
    preview = client.post(url + "/layout/preview", data=data)
    assert b"Apply the reviewed schema to this draft" in preview.data
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "review_token": review_token(preview.data), "confirm": "yes"},
        ).status_code
        == 303
    )
    projects = service(client)
    assert projects.schema(pid) == SCHEMA
    assert projects.view(pid).plan is None
    projects.add_file(pid, 2, PREFIX + "/entry.lua", BytesIO(b"x"), 1)
    assert projects.view(pid).plan is not None
    assert (
        client.post(
            url + "/layout/preview",
            data={**layout_data(csrf, 3), "schema": ""},
        ).status_code
        == 400
    )


def test_editor_preview_rejects_changed_source_bytes(client: FlaskClient) -> None:
    csrf = token(client)
    url = new_project(client, csrf, "Jet")
    projects = service(client)
    pid = project_id(url)
    updated = projects.add_file(pid, 1, "Jet/entry.lua", BytesIO(b"x"), 1)
    data = layout_data(csrf, 2, "/ => Mods/aircraft")
    preview = client.post(url + "/layout/preview", data=data)
    (
        FileProjectStorage(private(client) / "payloads").path(updated.payload_id)
        / "Jet"
        / "entry.lua"
    ).write_bytes(b"y")
    result = client.post(
        url + "/layout/apply",
        data={**data, "confirm": "yes", "review_token": review_token(preview.data)},
    )
    assert result.status_code == 409
    assert projects.get(pid).revision == 2


def test_schema_merge_uses_explicit_canonical_destination(client: FlaskClient) -> None:
    csrf = token(client)
    url = import_jet(client, csrf)
    pid = project_id(url)
    base = url + "/merge/key"
    result = client.post(
        base + "/stage",
        data={
            "csrf_token": csrf,
            "revision": "1",
            "mode": "zip",
            "paths": "update.zip",
            "files": (
                archive({"Hotfix/entry.lua": b"changed", "Hotfix/new.lua": b"new"}),
                "update.zip",
            ),
        },
    )
    assert result.status_code == 303
    assert b"Pinned schema" in client.get(base + "/map").data
    assert (
        client.post(
            base + "/map",
            data={
                "csrf_token": csrf,
                "source": "Hotfix",
                "destination": "Wrong",
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            base + "/map",
            data={
                "csrf_token": csrf,
                "source": "Hotfix",
                "destination": PREFIX,
            },
        ).status_code
        == 303
    )
    assert (
        client.post(
            base + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": preview_key(client, base),
                "version": "2",
                "replace": PREFIX + "/entry.lua",
            },
        ).status_code
        == 303
    )
    assert service(client).schema(pid) == SCHEMA
    result = client.post(url + "/export", data={"csrf_token": csrf, "revision": "2"}, buffered=True)
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Jet/" + PREFIX + "/entry.lua") == b"changed"
        assert zipped.read("Jet/" + PREFIX + "/new.lua") == b"new"


def test_export_compare_deploy_and_remove_share_canonical_tree(
    client: FlaskClient,
    tmp_path: Path,
) -> None:
    root = tmp_path / "game"
    (root / PREFIX).mkdir(parents=True)
    live = root / PREFIX / "entry.lua"
    live.write_bytes(b"before")
    csrf = token(client)
    url = import_jet(client, csrf, root)
    pid = project_id(url)
    service_ = service(client)
    deploy = deployments(client)
    review = deploy.preview(pid, 1)
    assert PREFIX + "/entry.lua" in {row.path for row in review.rows}
    result = client.post(url + "/export", data={"csrf_token": csrf, "revision": "1"}, buffered=True)
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Jet/" + PREFIX + "/entry.lua") == b"original"
    deploy.deploy(pid, 1, expected_review=review.token)
    assert live.read_bytes() == b"original"
    assert not (root / "Jet").exists()
    deployed_preview = client.post(url + "/layout/preview", data=layout_data(csrf, 1))
    assert deployed_preview.status_code == 200
    assert b"Active deployment" in deployed_preview.data
    journal = deploy.list()[pid]
    current = service_.update(
        pid,
        1,
        replace(META, version="3"),
        destination=DestinationDetails("Elsewhere", str(tmp_path / "else")),
    )
    assert current.revision == 2
    assert deploy.list()[pid] == journal
    deploy.remove(pid, journal.id)
    assert live.read_bytes() == b"before"


def test_noncanonical_committed_payload_is_blocked_without_remapping(
    client: FlaskClient,
    tmp_path: Path,
) -> None:
    root = tmp_path / "target"
    root.mkdir()
    csrf = token(client)
    url = import_jet(client, csrf, root)
    pid = project_id(url)
    project = service(client).get(pid)
    (
        FileProjectStorage(private(client) / "payloads").path(project.payload_id) / "wrong.txt"
    ).write_bytes(b"wrong")
    assert service(client).view(pid).plan is None
    with pytest.raises(PackageError, match="outside"):
        service(client).preview(pid)
    assert (
        client.post(url + "/export", data={"csrf_token": csrf, "revision": "1"}).status_code == 400
    )
    with pytest.raises(PackageError, match="outside"):
        deployments(client).preview(pid, 1)
    with pytest.raises(PackageError, match="outside"):
        deployments(client).deploy(pid, 1)
    assert not list(root.iterdir())


def test_schema_merge_does_not_double_prefix_canonical_entries(client: FlaskClient) -> None:
    from ovgme_builder.domain.package import PayloadEntry

    csrf = token(client)
    pid = project_id(import_jet(client, csrf))
    projects = service(client)
    canonical = (PayloadEntry(PREFIX + "/entry.lua", size=3),)
    with pytest.raises(PackageError, match="violates"):
        projects.map_update(pid, 1, canonical, "", "Mods/aircraft")
    assert projects.map_update(pid, 1, canonical, "", "")[canonical[0].path] == canonical[0]
    # Directory-only folder updates remain valid, including generated parent directories.
    folder = PayloadEntry("NewFolder", directory=True)
    mapped = projects.map_update(pid, 1, (folder,), "", PREFIX)
    assert mapped[PREFIX + "/NewFolder"] == folder
    assert mapped["Mods"].directory


def test_editor_can_map_directory_only_draft(client: FlaskClient) -> None:
    csrf = token(client)
    url = new_project(client, csrf, "Jet")
    pid = project_id(url)
    projects = service(client)
    projects.create_folder(pid, 1, "Jet")
    data = layout_data(csrf, 2, "/ => Mods/aircraft")
    review = client.post(url + "/layout/preview", data=data)
    assert review.status_code == 200
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "review_token": review_token(review.data), "confirm": "yes"},
        ).status_code
        == 303
    )
    assert projects.schema(pid) == SCHEMA
    assert [entry.path for entry in projects.entries(pid)] == ["Mods", "Mods/aircraft", PREFIX]
    assert projects.view(pid).plan is None
