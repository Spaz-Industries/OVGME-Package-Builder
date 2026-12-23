import re
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient
from test_web_editor import new_project, token

from ovgme_builder import create_app
from ovgme_builder.application.merge_sessions import MergeSessions
from ovgme_builder.domain.deployment_progress import DeploymentCancelled
from ovgme_builder.domain.project import RevisionConflict


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True}).test_client()


def seeded(client: FlaskClient) -> tuple[str, str]:
    csrf = token(client)
    project = new_project(client, csrf)
    assert (
        client.post(
            project + "/files",
            data={
                "csrf_token": csrf,
                "revision": "1",
                "paths": ["Mods/change", "Mods/same", "Mods/keep", "Mods/remove"],
                "files": [
                    (BytesIO(value), "file") for value in (b"old", b"same", b"keep", b"remove")
                ],
            },
        ).status_code
        == 200
    )
    return project, csrf


def archive(entries: dict[str, bytes]) -> BytesIO:
    result = BytesIO()
    with ZipFile(result, "w") as zipped:
        for path, data in entries.items():
            zipped.writestr(path, data)
    result.seek(0)
    return result


def preview_key(client: FlaskClient, review: str) -> str:
    result = re.search(rb'name="preview_key" value="([^"]+)"', client.get(review).data)
    assert result
    return result.group(1).decode()


def test_zip_merge_preserves_history_and_explicit_decisions(client: FlaskClient) -> None:
    project, csrf = seeded(client)
    assert b"Merge update" in client.get(project).data
    assert b"Update source" in client.get(project + "/merge").data
    review = project + "/merge/key"
    result = client.post(
        review + "/stage",
        data={
            "csrf_token": csrf,
            "revision": "2",
            "mode": "zip",
            "source": "Hotfix",
            "destination": "Mods",
            "paths": "update.zip",
            "files": (
                archive(
                    {
                        "Hotfix/change": b"new",
                        "Hotfix/same": b"same",
                        "Hotfix/add": b"added",
                        "outside": b"ignore",
                    }
                ),
                "update.zip",
            ),
        },
    )
    assert result.status_code == 303, result.data
    assert result.location == review + "/map"
    assert b"Hotfix/change" in client.get(review + "/map").data
    assert (
        client.post(
            review + "/map",
            data={
                "csrf_token": csrf,
                "source": "Hotfix",
                "destination": "Mods",
            },
        ).status_code
        == 303
    )
    page = client.get(review)
    assert page.status_code == 200
    assert all(value in page.data for value in (b"Changed", b"Identical", b"Not in update"))
    assert b"outside" not in page.data
    status = client.get(review + "/status").get_json()
    assert status is not None and status["phase"] == "Comparing package files"
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": preview_key(client, review),
                "version": "2.0",
                "replace": "Mods/change",
                "remove": "Mods/remove",
            },
        ).status_code
        == 303
    )
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "version": "2.0",
            },
        ).status_code
        == 409
    )
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "3"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Demo/Mods/change") == b"new"
        assert zipped.read("Demo/Mods/keep") == b"keep"
        assert zipped.read("Demo/Mods/add") == b"added"
        assert zipped.read("VERSION.txt") == b"2.0"
        assert "Demo/Mods/remove" not in zipped.namelist()
    assert (
        client.post(
            project + "/history/2/restore",
            data={
                "csrf_token": csrf,
                "revision": "3",
                "confirm": "yes",
            },
        ).status_code
        == 303
    )
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "4"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Demo/Mods/change") == b"old"
        assert zipped.read("Demo/Mods/remove") == b"remove"


def stage_folder(client: FlaskClient, project: str, csrf: str, key: str = "folder") -> str:
    review = project + "/merge/" + key
    response = client.post(
        review + "/stage",
        data={
            "csrf_token": csrf,
            "revision": "2",
            "mode": "files",
            "source": "Wrapper",
            "destination": "Mods",
            "paths": ["Wrapper/change", "Wrapper/new"],
            "files": [(BytesIO(b"new"), "change"), (BytesIO(b"new"), "new")],
            "folders": "Wrapper/Empty",
        },
    )
    assert response.status_code == 303, response.data
    assert (
        client.post(
            review + "/map",
            data={
                "csrf_token": csrf,
                "source": "Wrapper",
                "destination": "Mods",
            },
        ).status_code
        == 303
    )
    return review


def test_files_keep_default_and_empty_folder(client: FlaskClient) -> None:
    project, csrf = seeded(client)
    review = stage_folder(client, project, csrf)
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": preview_key(client, review),
                "version": "2",
            },
        ).status_code
        == 303
    )
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "3"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Demo/Mods/change") == b"old"
        assert zipped.read("Demo/Mods/new") == b"new"
        assert "Demo/Mods/Empty/" in zipped.namelist()


@pytest.mark.parametrize("path", ["../escape", "Mods/CHANGE", "Mods/change/child"])
def test_unsafe_update_rejected(client: FlaskClient, path: str) -> None:
    project, csrf = seeded(client)
    review = project + "/merge/unsafe"
    response = client.post(
        review + "/stage",
        data={
            "csrf_token": csrf,
            "revision": "2",
            "mode": "zip",
            "paths": "update.zip",
            "files": (archive({path: b"bad"}), "update.zip"),
        },
    )
    if path.startswith("../"):
        assert response.status_code == 400
    else:
        assert response.status_code == 303
        assert client.post(review + "/map", data={"csrf_token": csrf}).status_code == 400
    assert b"Revision 2" in client.get(project).data


def test_invalid_choices_stale_and_cancel(client: FlaskClient) -> None:
    project, csrf = seeded(client)
    review = stage_folder(client, project, csrf)
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "replace": "Mods/keep",
                "preview_key": preview_key(client, review),
            },
        ).status_code
        == 400
    )
    review = stage_folder(client, project, csrf)
    assert client.post(review + "/cancel", data={"csrf_token": csrf}).status_code == 303
    assert client.get(review).status_code == 409
    review = stage_folder(client, project, csrf)
    key = preview_key(client, review)
    assert (
        client.post(
            project + "/folders",
            data={
                "csrf_token": csrf,
                "revision": "2",
                "path": "Other",
            },
        ).status_code
        == 303
    )
    assert client.get(review).status_code == 409
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": key,
            },
        ).status_code
        == 409
    )


def test_stage_cancel_during_operation() -> None:
    from uuid import uuid4

    sessions = MergeSessions()
    project = uuid4()
    with pytest.raises(DeploymentCancelled), sessions.start("owner", project, 1, "key") as stage:
        with pytest.raises(RevisionConflict), sessions.start("owner", project, 1, "another"):
            pass
        sessions.cancel("owner", project, "key")
        assert stage.status()["cancelable"] is False
        stage.checkpoint()
    assert not stage.root.exists()
    with sessions.start("owner", project, 1, "new") as stage:
        stage.commit()
        with pytest.raises(RevisionConflict):
            sessions.cancel("owner", project, "new")
    assert stage.root.exists()


def test_remapping_invalidates_earlier_confirmation(client: FlaskClient) -> None:
    project, csrf = seeded(client)
    review = stage_folder(client, project, csrf)
    old = preview_key(client, review)
    assert (
        client.post(
            review + "/map",
            data={
                "csrf_token": csrf,
                "source": "Wrapper",
                "destination": "New/Sub",
            },
        ).status_code
        == 303
    )
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": old,
            },
        ).status_code
        == 409
    )
    assert b"New/Sub/new" in client.get(review).data
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": preview_key(client, review),
            },
        ).status_code
        == 303
    )


def test_cancel_during_copy_keeps_original(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ovgme_builder.application.merge_sessions import MergeStage
    from ovgme_builder.domain.deployment_progress import DeploymentProgress
    from ovgme_builder.domain.upload import UploadFile
    from ovgme_builder.infrastructure import project_storage

    project, csrf = seeded(client)
    review = stage_folder(client, project, csrf)
    from ovgme_builder.infrastructure.update_source import copy_update

    copy = copy_update

    def cancel_copy(upload: UploadFile, target: Path, progress: DeploymentProgress) -> None:
        copy(upload, target, progress)
        assert isinstance(progress, MergeStage)
        progress.cancel()

    monkeypatch.setattr(project_storage, "copy_update", cancel_copy)
    result = client.post(
        review + "/apply",
        data={
            "csrf_token": csrf,
            "confirm": "yes",
            "preview_key": preview_key(client, review),
        },
    )
    assert result.status_code == 400
    assert b"canceled" in result.data
    assert b"Revision 2" in client.get(project).data
    assert client.get(review).status_code == 409
    root = Path(client.application.config["PROJECT_DATA_ROOT"]) / "payloads"
    assert len(list(root.iterdir())) == 2


def test_merging_deployed_project_does_not_touch_live_files(
    client: FlaskClient, tmp_path: Path
) -> None:
    from uuid import UUID

    from ovgme_builder.application.deployments import DeploymentService
    from ovgme_builder.application.projects import ProjectService
    from ovgme_builder.domain.project import DestinationDetails

    project, csrf = seeded(client)
    project_id = UUID(project.rsplit("/", 1)[-1])
    projects: ProjectService = client.application.extensions["ovgme_projects"]
    deploy: DeploymentService = client.application.extensions["ovgme_deployments"]
    root = tmp_path / "live"
    root.mkdir()
    saved = projects.update(
        project_id,
        2,
        projects.get(project_id).metadata,
        destination=DestinationDetails("Live", str(root)),
    )
    deploy.deploy(project_id, saved.revision)
    installed = deploy.list()[project_id]
    review = project + "/merge/hotfix"
    assert (
        client.post(
            review + "/stage",
            data={
                "csrf_token": csrf,
                "revision": str(saved.revision),
                "mode": "files",
                "paths": "Mods/change",
                "files": (BytesIO(b"new"), "change"),
            },
        ).status_code
        == 303
    )
    assert client.post(review + "/map", data={"csrf_token": csrf}).status_code == 303
    assert (
        client.post(
            review + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": preview_key(client, review),
                "replace": "Mods/change",
                "version": "2.0",
            },
        ).status_code
        == 303
    )
    assert (root / "Mods/change").read_bytes() == b"old"
    assert deploy.list()[project_id] == installed
    assert projects.get(project_id).revision == saved.revision + 1
