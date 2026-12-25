from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from sqlite3 import IntegrityError, connect
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient
from test_merge import seeded
from test_web_editor import issue, token

from ovgme_builder import create_app, create_project_service
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails
from ovgme_builder.domain.templates import TemplateNotFound
from ovgme_builder.domain.upload import UploadFile

META = PackageMetadata("Base Mod", TargetProfile.GENERIC, "1.2", "Description", "Author")


def test_save_historical_template_and_instantiate_after_source_deleted(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = service.create(META, destination=DestinationDetails("Private", "C:/MyGame"))
    project = service.add_files(
        project.id, 1, (UploadFile("Mods/aircraft/file.lua", BytesIO(b"abc"), 3),), ("Empty",)
    )
    latest = service.update(project.id, 2, PackageMetadata("Changed", TargetProfile.INSTALLATION))
    source, folders = service.template_source(project.id, 2)
    assert source == project
    assert folders == ("Empty", "Mods", "Mods/aircraft")
    template = service.save_template(project.id, 2, "Aircraft starter", include_folders=True)
    assert template.metadata == META
    assert template.folders == folders
    assert service.get(project.id) == latest
    assert service.entries(project.id)[-1].path.endswith("file.lua")
    service.delete(project.id, latest.revision)
    reopened = create_project_service(tmp_path)
    assert reopened.template(template.id) == template
    created = reopened.instantiate_template(template.id, META)
    another = reopened.instantiate_template(
        template.id,
        PackageMetadata("Other", TargetProfile.GENERIC, "2"),
        destination=DestinationDetails("Another destination", str(tmp_path / "game")),
    )
    assert created.id != another.id and created.payload_id != another.payload_id
    assert created.revision == another.revision == 1
    assert created.destination == DestinationDetails()
    assert all(entry.directory for entry in reopened.entries(created.id))
    assert tuple(entry.path for entry in reopened.entries(another.id)) == folders
    reopened.add_file(created.id, 1, "Mods/aircraft/new.lua", BytesIO(b"new"), 3)
    assert all(entry.directory for entry in reopened.entries(another.id))
    assert reopened.template(template.id) == template
    reopened.delete_template(template.id)
    assert reopened.get(another.id) == another
    with pytest.raises(TemplateNotFound):
        reopened.template(template.id)
    with pytest.raises(TemplateNotFound):
        reopened.delete_template(template.id)


def test_save_metadata_only_is_independent(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = service.create(META)
    project = service.create_folder(project.id, 1, "Mods/Example")
    template = service.save_template(project.id, 2, "Defaults", include_folders=False)
    assert template.folders == ()
    instance = service.instantiate_template(template.id, META)
    assert service.entries(instance.id) == ()
    assert instance.revision == 1


def test_custom_template_expands_parents_and_paginates(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    # Deliberately share timestamps, including across the page boundary, to
    # reproduce coarse clock resolution on Windows without relying on timing.
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with patch("ovgme_builder.application.projects.datetime") as clock:
        clock.now.side_effect = [start] + [
            start + timedelta(seconds=number // 5) for number in range(50)
        ]
        custom = service.create_template("Custom", META, ("Mods/aircraft", "Other"))
        assert custom.folders == ("Mods", "Mods/aircraft", "Other")
        templates = [custom]
        for number in range(50):
            templates.append(service.create_template(f"Template {number}", META, ()))
    page = service.templates()
    assert len(page.items) == 50 and page.has_more
    next_page = service.templates(50)
    assert len(next_page.items) == 1 and not next_page.has_more
    # Match the documented query order: newest timestamp first, UUID ascending
    # within ties. Verify all records are present exactly once across both pages.
    expected = sorted(templates, key=lambda template: template.id.hex)
    expected.sort(key=lambda template: template.created_at, reverse=True)
    results = page.items + next_page.items
    assert [item.id for item in results] == [template.id for template in expected]
    assert next(item.folder_count for item in results if item.id == custom.id) == 3
    with pytest.raises(PackageError, match="Invalid template page"):
        service.templates(-1)


@pytest.mark.parametrize(
    "folders",
    [
        ("../escape",),
        ("A", "a"),
        ("A/B", "a/C"),
        ("NUL",),
        ("A", "A"),
        ("C:/outside",),
        ("a\\b",),
    ],
)
def test_invalid_template_paths_rejected(tmp_path: Path, folders: tuple[str, ...]) -> None:
    service = create_project_service(tmp_path)
    with pytest.raises(PackageError):
        service.create_template("Bad", META, folders)
    assert not service.templates().items


def test_template_labels_limits_and_rollback(tmp_path: Path) -> None:
    service = create_project_service(tmp_path, ArchiveLimits(max_entries=4))
    meta = PackageMetadata("Base", TargetProfile.GENERIC)
    with pytest.raises(PackageError, match="Template name"):
        service.create_template("bad\nlabel", meta, ())
    with pytest.raises(PackageError, match="entry count"):
        service.create_template("Too many", meta, ("A/B/C/D",))
    template = service.create_template("Good", meta, ("A/B",))
    with pytest.raises(PackageError, match="entry count"):
        service.instantiate_template(template.id, META)
    assert not service.list()
    with connect(tmp_path / "projects.sqlite3") as db:
        db.execute(
            "CREATE TRIGGER fail_project BEFORE INSERT ON projects "
            "BEGIN SELECT RAISE(ABORT, 'failure'); END"
        )
    with pytest.raises(IntegrityError):
        service.instantiate_template(template.id, meta)
    assert not service.list()
    assert not list((tmp_path / "payloads").iterdir())
    assert service.template(template.id) == template


def test_v4_migration_keeps_revisions_and_deployment(tmp_path: Path) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True})
    from ovgme_builder.application.deployments import DeploymentService
    from ovgme_builder.application.projects import ProjectService

    projects: ProjectService = app.extensions["ovgme_projects"]
    deployment: DeploymentService = app.extensions["ovgme_deployments"]
    root = tmp_path / "game"
    root.mkdir()
    project = projects.create(META, destination=DestinationDetails("Game", str(root)))
    project = projects.add_file(project.id, 1, "file.txt", BytesIO(b"mod"), 3)
    deployment.deploy(project.id, project.revision)
    installed = deployment.list()[project.id]
    db_path = tmp_path / "private" / "projects.sqlite3"
    with connect(db_path) as db:
        db.execute("DROP TABLE project_revision_schemas")
        db.execute("DROP TABLE package_schemas")
        db.execute("DROP TABLE package_templates")
        db.execute("PRAGMA user_version = 4")
    reopened = create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True})
    service: ProjectService = reopened.extensions["ovgme_projects"]
    deploy: DeploymentService = reopened.extensions["ovgme_deployments"]
    assert service.history(project.id).revisions[0] == project
    assert len(service.history(project.id).revisions) == 2
    template = service.save_template(project.id, 2, "Deployed starter", include_folders=True)
    instance = service.instantiate_template(template.id, META)
    assert instance.destination == DestinationDetails()
    assert deploy.list() == {project.id: installed}
    assert (root / "file.txt").read_bytes() == b"mod"
    with connect(db_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 8


def test_tampered_stored_path_is_not_instantiated(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    template = service.create_template("Starter", META, ("Folder",))
    with connect(tmp_path / "projects.sqlite3") as db:
        db.execute(
            "UPDATE package_templates SET folders=? WHERE id=?", ('["../escape"]', template.id.hex)
        )
    with pytest.raises(PackageError):
        service.instantiate_template(template.id, META)
    assert service.list() == ()
    assert not (tmp_path / "escape").exists()


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path, "TESTING": True}).test_client()


def test_web_save_use_delete_and_duplicate_submission(client: FlaskClient) -> None:
    source, csrf = seeded(client)
    assert b"Save as template" in client.get(source).data
    assert b"Save as template" in client.get(source + "/history").data
    uri = source + "/history/2/template"
    assert b"Mods/" in client.get(uri).data
    form = {
        "csrf_token": csrf,
        "submission_id": issue(client, csrf, uri),
        "label": "Starter",
        "include_folders": "yes",
    }
    result = client.post(uri, data=form)
    assert result.status_code == 303 and result.location
    detail = result.location
    assert client.post(uri, data=form).status_code == 409
    assert b"Starter" in client.get("/templates").data
    assert b"Mods/" in client.get(detail).data
    endpoint = detail + "/instantiate"
    form = {
        "csrf_token": csrf,
        "submission_id": issue(client, csrf, endpoint),
        "name": "Generated",
        "target": "generic",
        "version": "3",
    }
    response = client.post(endpoint, data=form)
    assert response.status_code == 303 and response.location
    project = response.location
    assert client.post(endpoint, data=form).status_code == 409
    assert client.post(detail + "/delete", data={"csrf_token": csrf}).status_code == 400
    assert (
        client.post(detail + "/delete", data={"csrf_token": csrf, "confirm": "yes"}).status_code
        == 303
    )
    assert client.get(detail).status_code == 404
    assert client.get(project).status_code == 200
    assert b"Revision 1" in client.get(project).data
    assert (
        client.post(
            project + "/files",
            data={
                "csrf_token": csrf,
                "revision": "1",
                "paths": "Mods/new.txt",
                "files": (BytesIO(b"new"), "new.txt"),
            },
        ).status_code
        == 200
    )
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "2"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Generated/Mods/new.txt") == b"new"
        assert zipped.read("VERSION.txt") == b"3"
        assert "Generated/Mods/change" not in zipped.namelist()


def test_web_new_template_and_invalid_requests(client: FlaskClient) -> None:
    csrf = token(client)
    assert b"New template" in client.get("/templates/new").data
    assert b"Base directory (optional)" not in client.get("/templates/new").data
    data = {
        "csrf_token": csrf,
        "submission_id": issue(client, csrf, "/templates"),
        "label": "Scratch",
        "name": "Example",
        "target": "generic",
        "folders": "Mods/aircraft\nOther",
    }
    response = client.post("/templates", data=data)
    assert response.status_code == 303 and response.location
    assert b"Mods/aircraft/" in client.get(response.location).data
    assert client.post("/templates", data=data).status_code == 409
    missing = "/templates/" + str(uuid4())
    assert client.get(missing).status_code == 404
    assert client.get("/templates?offset=-1").status_code == 400
    assert client.post(missing + "/delete", data={"confirm": "yes"}).status_code == 403
    assert b"0 saved" in client.get("/").data
