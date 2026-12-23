from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient

from ovgme_builder import create_app
from ovgme_builder.application.form_submissions import FormSubmissions
from ovgme_builder.domain.limits import ArchiveLimits


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path, "TESTING": True}).test_client()


def token(client: FlaskClient) -> str:
    client.get("/")
    with client.session_transaction() as session:
        value = session["csrf_token"]
        assert isinstance(value, str)
        return value


def issue(client: FlaskClient, csrf: str, action: str) -> str:
    submissions: FormSubmissions = client.application.extensions["ovgme_form_submissions"]
    return submissions.issue(csrf, action)


def new_project(client: FlaskClient, csrf: str, name: str = "Demo") -> str:
    response = client.post(
        "/projects",
        data={
            "name": name,
            "target": "saved_games",
            "version": "1.2",
            "csrf_token": csrf,
            "submission_id": issue(client, csrf, "/projects"),
        },
    )
    assert response.status_code == 303
    assert response.location
    return response.location


def test_project_editor_and_batch_api(client: FlaskClient) -> None:
    csrf = token(client)
    project = new_project(client, csrf)
    draft = client.get(project)
    assert b"Package payload must contain at least one file" in draft.data
    assert b"Download ZIP" in draft.data

    response = client.post(
        project + "/files",
        data={
            "revision": "1",
            "paths": ["Mods/a.txt", "Mods/b.txt"],
            "files": [(BytesIO(b"alpha"), "a.txt"), (BytesIO(b"beta"), "b.txt")],
            "folders": "Empty",
        },
        headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"url": project}
    assert b"Validation passed" in client.get(project).data

    for endpoint, form, revision in (
        ("folders", {"path": "Mods/Textures"}, 2),
        ("rename", {"path": "Mods/a.txt", "name": "changed.txt"}, 3),
        ("remove", {"path": "Mods/b.txt", "confirm": "yes"}, 4),
        ("metadata", {"name": "Renamed", "target": "installation", "version": "2"}, 5),
    ):
        result = client.post(
            project + "/" + endpoint,
            data={**form, "revision": str(revision), "csrf_token": csrf},
        )
        assert result.status_code == 303

    preview = client.get(project)
    assert b"Renamed/Mods/changed.txt" in preview.data
    assert b"Renamed/Mods/b.txt" not in preview.data
    assert b"DCS installation directory" in preview.data
    download = client.post(
        project + "/export", data={"revision": "6", "csrf_token": csrf}, buffered=True
    )
    assert download.status_code == 200
    assert "Renamed.zip" in download.headers["Content-Disposition"]
    with ZipFile(BytesIO(download.data)) as archive:
        assert archive.read("Renamed/Mods/changed.txt") == b"alpha"
        assert "Renamed/Empty/" in archive.namelist()

    duplicated = client.post(
        project + "/duplicate",
        data={
            "revision": "6",
            "csrf_token": csrf,
            "submission_id": issue(client, csrf, project + "/duplicate"),
        },
    )
    assert duplicated.status_code == 303
    assert duplicated.location and duplicated.location != project
    assert b"Renamed/Mods/changed.txt" in client.get(duplicated.location).data
    deleted = client.post(
        project + "/delete", data={"revision": "6", "confirm": "yes", "csrf_token": csrf}
    )
    assert deleted.status_code == 303
    assert client.get(project).status_code == 404
    assert client.get(duplicated.location).status_code == 200


@pytest.mark.parametrize("async_request", [False, True])
@pytest.mark.parametrize("renamed", [False, True])
def test_package_import(client: FlaskClient, async_request: bool, renamed: bool) -> None:
    csrf = token(client)
    source = BytesIO()
    with ZipFile(source, "w") as archive:
        archive.writestr("Imported/Mods/a.txt", b"payload")
        archive.writestr("VERSION.TXT", "v1.0.0.0 Hotfix" if renamed else "1.0.0.0")
    source.seek(0)
    filename = "Imported-download.zip" if renamed else "Imported.zip"
    response = client.post(
        "/import",
        data={
            "archive": (source, filename),
            "target": "installation",
            "csrf_token": csrf,
            "submission_id": issue(client, csrf, "/import"),
        },
        headers={"Accept": "application/json"} if async_request else {},
    )
    if async_request:
        assert response.status_code == 200
        location = response.get_json()["url"]
    else:
        assert response.status_code == 303
        location = response.location
    assert location
    editor = client.get(location)
    assert b"Imported/Mods/a.txt" in editor.data
    expected_version = b"v1.0.0.0 Hotfix" if renamed else b"1.0.0.0"
    assert expected_version + b"</textarea>" in editor.data
    assert b"Version label; numeric or descriptive ASCII text" in editor.data
    if renamed:
        assert b"Imported using the internal mod folder: Imported." in editor.data
    updated_version = "v1.0.0.1 Hotfix\nRelease notes" if renamed else "1.0.0.1"
    updated = client.post(
        location + "/metadata",
        data={
            "revision": "1",
            "name": "Imported",
            "version": updated_version,
            "target": "installation",
            "csrf_token": csrf,
        },
    )
    assert updated.status_code == 303
    downloaded = client.post(
        location + "/export", data={"revision": "2", "csrf_token": csrf}, buffered=True
    )
    assert downloaded.status_code == 200
    with ZipFile(BytesIO(downloaded.data)) as rebuilt:
        assert rebuilt.read("VERSION.txt") == updated_version.encode("ascii")
        assert rebuilt.read("Imported/Mods/a.txt") == b"payload"


def test_web_rejects_csrf_remote_host_and_unconfirmed_deletion(client: FlaskClient) -> None:
    csrf = token(client)
    project = new_project(client, csrf)
    assert (
        client.post("/projects", data={"name": "CSRF", "target": "saved_games"}).status_code == 403
    )
    assert client.post("/projects", data={"csrf_token": "é"}).status_code == 403
    assert client.get("/", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
    assert client.get("/", headers={"Host": "attacker.example"}).status_code == 400
    for route in ("delete", "remove"):
        response = client.post(project + "/" + route, data={"revision": "1", "csrf_token": csrf})
        assert response.status_code == 400
    assert client.get(project).status_code == 200
    response = client.get("/")
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    ("route", "payload", "status"),
    [
        ("metadata", {"revision": "garbage"}, 400),
        ("metadata", {"revision": "1", "target": "bad", "name": "X"}, 400),
        ("metadata", {"revision": "99", "target": "saved_games", "name": "X"}, 409),
        ("export", {"revision": "1"}, 400),
        ("files", {"revision": "1", "paths": "a.txt"}, 400),
        ("files", {"revision": "1"}, 400),
        ("folders", {"revision": "1", "path": "../escape"}, 400),
    ],
)
def test_invalid_mutations_are_reported(
    client: FlaskClient, route: str, payload: dict[str, str], status: int
) -> None:
    csrf = token(client)
    project = new_project(client, csrf)
    response = client.post(
        project + "/" + route,
        data={**payload, "csrf_token": csrf},
        headers={"Accept": "application/json"},
    )
    assert response.status_code == status
    assert response.get_json()["error"]
    assert b"Revision 1" in client.get(project).data


def test_bad_import_and_unsafe_filename(client: FlaskClient) -> None:
    csrf = token(client)
    for data in (
        {"target": "saved_games"},
        {"target": "saved_games", "archive": (BytesIO(b"bad"), "../escape.zip")},
        {"target": "saved_games", "archive": (BytesIO(b"bad"), "Demo.zip")},
    ):
        response = client.post(
            "/import",
            data={**data, "csrf_token": csrf, "submission_id": issue(client, csrf, "/import")},
        )
        assert response.status_code == 400
    assert b"Start your first mod package" in client.get("/").data


def test_request_and_archive_limits(tmp_path: Path) -> None:
    client = create_app(
        {
            "PROJECT_DATA_ROOT": tmp_path,
            "ARCHIVE_LIMITS": ArchiveLimits(max_archive_bytes=25, max_metadata_bytes=3),
            "MAX_CONTENT_LENGTH": 4096,
        }
    ).test_client()
    csrf = token(client)
    bigger = client.post(
        "/import",
        data={
            "archive": (BytesIO(b"x" * 50), "Demo.zip"),
            "target": "saved_games",
            "csrf_token": csrf,
        },
    )
    assert bigger.status_code == 400
    too_large = client.post(
        "/import",
        data={
            "archive": (BytesIO(b"x" * 5000), "Demo.zip"),
            "target": "saved_games",
            "csrf_token": csrf,
        },
    )
    assert too_large.status_code == 413
    assert b"Upload request exceeds the size limit" in too_large.data
    assert b"4,096 bytes" in too_large.data
    long_description = client.post(
        "/projects",
        data={"name": "Demo", "target": "saved_games", "description": "long", "csrf_token": csrf},
    )
    assert long_description.status_code == 400


def test_metadata_html_is_escaped(client: FlaskClient) -> None:
    csrf = token(client)
    response = client.post(
        "/projects",
        data={
            "name": "Demo",
            "target": "saved_games",
            "description": "<script>alert(1)</script>",
            "csrf_token": csrf,
            "submission_id": issue(client, csrf, "/projects"),
        },
    )
    assert response.status_code == 303
    assert response.location
    content = client.get(response.location).data
    assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert b"<script>alert(1)</script>" not in content


def test_request_limits_align_with_package_limits(tmp_path: Path) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path})
    limits = ArchiveLimits()
    assert app.config["MAX_CONTENT_LENGTH"] > round(3.09 * 1024**3)
    assert app.config["MAX_FORM_PARTS"] >= 2 * limits.max_entries + 2


def test_multipart_limit_message_and_atomicity(tmp_path: Path) -> None:
    client = create_app({"PROJECT_DATA_ROOT": tmp_path, "MAX_FORM_PARTS": 3}).test_client()
    csrf = token(client)
    project = new_project(client, csrf)
    response = client.post(
        project + "/files",
        data={
            "revision": "1",
            "paths": ["a.txt", "b.txt"],
            "files": [(BytesIO(b"a"), "a.txt"), (BytesIO(b"b"), "b.txt")],
        },
        headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
    )
    assert response.status_code == 413
    assert "Maximum form parts: 3" in response.get_json()["error"]
    assert b"Revision 1" in client.get(project).data


def test_batch_limit_rejection_is_explicit(tmp_path: Path) -> None:
    client = create_app(
        {"PROJECT_DATA_ROOT": tmp_path, "ARCHIVE_LIMITS": ArchiveLimits(max_total_bytes=3)}
    ).test_client()
    csrf = token(client)
    project = new_project(client, csrf)
    response = client.post(
        project + "/files",
        data={"revision": "1", "paths": "a.txt", "files": (BytesIO(b"1234"), "a.txt")},
        headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
    )
    assert response.status_code == 400
    assert "4 > 3 bytes" in response.get_json()["error"]
    assert b"Revision 1" in client.get(project).data


def test_custom_destination_creation_and_import(client: FlaskClient) -> None:
    csrf = token(client)
    index = client.get("/")
    assert b'value="generic" selected' in index.data
    assert b"Microsoft Flight Simulator" in index.data
    data = {
        "name": "Paint Scheme",
        "target": "generic",
        "version": "1.2.3.4",
        "destination_name": "Custom Application",
        "destination_root": r"C:\Apps\MyTool",
        "csrf_token": csrf,
    }
    created = client.post(
        "/projects", data={**data, "submission_id": issue(client, csrf, "/projects")}
    )
    assert created.status_code == 303
    assert created.location
    project = created.location
    editor = client.get(project)
    assert b"Custom Application" in editor.data
    assert rb"C:\Apps\MyTool" in editor.data
    response = client.post(
        project + "/files",
        data={
            "revision": "1",
            "paths": "config/colors.ini",
            "files": (BytesIO(b"blue"), "colors.ini"),
            "csrf_token": csrf,
        },
    )
    assert response.status_code == 200
    downloaded = client.post(
        project + "/export", data={"revision": "2", "csrf_token": csrf}, buffered=True
    )
    assert downloaded.status_code == 200
    with ZipFile(BytesIO(downloaded.data)) as archive:
        assert archive.read("Paint Scheme/config/colors.ini") == b"blue"
        assert archive.read("VERSION.txt") == b"1.2.3.4"
        assert all("MyTool" not in name for name in archive.namelist())
    imported = client.post(
        "/import",
        data={
            "archive": (BytesIO(downloaded.data), "Paint Scheme.zip"),
            "target": "msfs_community",
            "destination_name": "Another App",
            "destination_root": "/some/location",
            "csrf_token": csrf,
            "submission_id": issue(client, csrf, "/import"),
        },
    )
    assert imported.status_code == 303 and imported.location
    assert b"Another App" in client.get(imported.location).data
    assert b"/some/location" in client.get(imported.location).data
    updated = client.post(
        imported.location + "/metadata",
        data={
            "revision": "1",
            "name": "Paint Scheme",
            "target": "generic",
            "version": "1.2.3.4",
            "destination_name": "",
            "destination_root": "",
            "csrf_token": csrf,
        },
    )
    assert updated.status_code == 303
    assert b"Generic / custom application" in client.get(imported.location).data


def test_invalid_destination_is_atomic(client: FlaskClient) -> None:
    csrf = token(client)
    response = client.post(
        "/projects",
        data={
            "name": "Bad",
            "target": "generic",
            "destination_name": "x" * 121,
            "csrf_token": csrf,
        },
    )
    assert response.status_code == 400
    assert b"Destination" in response.data
    assert b"Start your first mod package" in client.get("/").data


def test_destination_reference_is_escaped(client: FlaskClient) -> None:
    csrf = token(client)
    result = client.post(
        "/projects",
        data={
            "name": "Custom",
            "target": "generic",
            "csrf_token": csrf,
            "submission_id": issue(client, csrf, "/projects"),
            "destination_name": "<script>alert(1)</script>",
            "destination_root": 'C:/Apps/"custom"',
        },
    )
    assert result.status_code == 303 and result.location
    for response in (client.get("/"), client.get(result.location)):
        assert b"<script>alert(1)</script>" not in response.data
        assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in response.data
    assert b"C:/Apps/&#34;custom&#34;" in client.get(result.location).data


def test_revision_history_review_and_confirmed_restore(client: FlaskClient) -> None:
    csrf = token(client)
    project = new_project(client, csrf)
    assert (
        client.post(
            project + "/folders", data={"revision": "1", "path": "Empty", "csrf_token": csrf}
        ).status_code
        == 303
    )
    assert b"Revision history" in client.get(project).data
    assert b"Compare / restore" in client.get(project + "/history").data
    review = client.get(project + "/history/1")
    assert review.status_code == 200
    assert b"Removed: 1" in review.data
    assert b"installed files" in review.data
    assert client.get(project + "/history/999").status_code == 404
    assert client.get(project + "/history?offset=-1").status_code == 400
    assert client.get(project + "/history/1?offset=-1").status_code == 400
    path = project + "/history/1/restore"
    assert client.post(path, data={"csrf_token": csrf, "revision": "2"}).status_code == 400
    assert client.post(path, data={"revision": "2", "confirm": "yes"}).status_code == 403
    data = {"csrf_token": csrf, "revision": "2", "confirm": "yes"}
    assert client.post(path, data=data).status_code == 303
    assert client.post(path, data=data).status_code == 409
    assert b"Current revision 3" in client.get(project + "/history").data
    assert b"Restore revision" not in client.get(project + "/history/3").data
