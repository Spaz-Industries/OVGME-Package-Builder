from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any, cast
from uuid import uuid4

import pytest
from flask.testing import FlaskClient

from ovgme_builder import create_app
from ovgme_builder.application.deployment_jobs import JobControl
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.deployment import DeploymentState
from ovgme_builder.domain.deployment_progress import (
    NO_PROGRESS,
    DeploymentCancelled,
    DeploymentProgress,
)
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.project import DestinationDetails, Project
from ovgme_builder.infrastructure import deployment_files

HEADERS = {"Accept": "application/json"}


@pytest.fixture
def setup_job(
    tmp_path: Path,
) -> tuple[FlaskClient, Path, Project, DeploymentService]:
    destination = tmp_path / "destination"
    destination.mkdir()
    (destination / "a.txt").write_bytes(b"original")
    app = create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True})
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    project = projects.create(
        PackageMetadata("Example", TargetProfile.GENERIC),
        destination=DestinationDetails(root=str(destination)),
    )
    project = projects.add_file(project.id, project.revision, "a.txt", BytesIO(b"mod"), 3)
    project = projects.add_file(project.id, project.revision, "b.txt", BytesIO(b"new"), 3)
    return (
        app.test_client(),
        destination,
        project,
        cast(DeploymentService, app.extensions["ovgme_deployments"]),
    )


type Setup = tuple[FlaskClient, Path, Project, DeploymentService]


def token(client: FlaskClient) -> str:
    with client.session_transaction() as session:
        if "csrf_token" not in session:
            session["csrf_token"] = "test-token"
        return cast(str, session["csrf_token"])


def start(client: FlaskClient, project: Project, revision: int | None = None) -> dict[str, str]:
    response = client.post(
        f"/projects/{project.id}/deploy",
        data={"confirm": "yes", "revision": revision or project.revision},
        headers={**HEADERS, "X-CSRF-Token": token(client)},
    )
    assert response.status_code == 202
    return cast(dict[str, str], response.json)


def status(client: FlaskClient, urls: dict[str, str]) -> dict[str, Any]:
    response = client.get(urls["status_url"], headers=HEADERS)
    assert response.status_code == 200
    return cast(dict[str, Any], response.json)


def cancel(client: FlaskClient, urls: dict[str, str]) -> dict[str, Any]:
    response = client.post(urls["cancel_url"], headers={**HEADERS, "X-CSRF-Token": token(client)})
    assert response.status_code == 200
    return cast(dict[str, Any], response.json)


def terminal(client: FlaskClient, urls: dict[str, str]) -> dict[str, Any]:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        snapshot = status(client, urls)
        if snapshot["state"] != "running":
            return snapshot
        sleep(0.02)
    pytest.fail("Deployment did not finish.")


def test_async_success_and_stale_revision(setup_job: Setup) -> None:
    client, destination, project, service = setup_job
    urls = start(client, project, revision=1)
    assert terminal(client, urls)["state"] == "failed"
    assert service.list() == {}
    urls = start(client, project)
    result = terminal(client, urls)
    assert result["state"] == "succeeded" and not result["can_cancel"]
    assert cancel(client, urls)["state"] == "succeeded"
    assert service.list()[project.id].state == DeploymentState.DEPLOYED
    assert (destination / "a.txt").read_bytes() == b"mod"
    assert (destination / "b.txt").read_bytes() == b"new"
    assert b"Deployed" in client.get("/").data
    assert client.get(f"/deployment-jobs/{uuid4()}", headers=HEADERS).status_code == 404


def test_cancel_staging_and_poll_while_database_locked(
    setup_job: Setup, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, destination, project, service = setup_job
    entered, proceed = Event(), Event()
    original = JobControl.advance

    def pause(job: JobControl, amount: int) -> None:
        original(job, amount)
        if not entered.is_set():
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(JobControl, "advance", pause)
    urls = start(client, project)
    try:
        assert entered.wait(5)
        snapshot = status(client, urls)
        assert snapshot["phase"] == "Staging files and backing up originals"
        assert snapshot["completed"] == 8 and snapshot["total"] == 14
        assert snapshot["current_file"] == "a.txt" and snapshot["can_cancel"]
        homepage = client.get("/")
        assert b"Deployment in progress" in homepage.data
        assert urls["status_url"].encode() in homepage.data
        duplicate = client.post(
            f"/projects/{project.id}/deploy",
            data={"confirm": "yes", "revision": project.revision},
            headers={**HEADERS, "X-CSRF-Token": token(client)},
        )
        assert duplicate.status_code == 409
        assert client.post(urls["cancel_url"], headers=HEADERS).status_code == 403
        assert cancel(client, urls)["cancel_requested"]
        assert not status(client, urls)["can_cancel"]
    finally:
        proceed.set()
    assert terminal(client, urls)["state"] == "cancelled"
    assert (destination / "a.txt").read_bytes() == b"original"
    assert not (destination / "b.txt").exists()
    assert not service.list()
    assert not list((tmp_path / "private" / "deployments").iterdir())


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_cancel_after_atomic_replace(
    setup_job: Setup, monkeypatch: pytest.MonkeyPatch, rollback_fails: bool
) -> None:
    client, destination, project, service = setup_job
    entered, proceed = Event(), Event()
    original = deployment_files._replace

    def pause(
        source: Path,
        root: Path,
        relative: str,
        expected: str | None,
        progress: DeploymentProgress = NO_PROGRESS,
        expected_size: int | None = None,
    ) -> None:
        if progress is NO_PROGRESS and rollback_fails:
            raise OSError("Simulated restore failure")
        original(source, root, relative, expected, progress, expected_size)
        if progress is not NO_PROGRESS and relative == "a.txt":
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(deployment_files, "_replace", pause)
    urls = start(client, project)
    try:
        assert entered.wait(5)
        assert (destination / "a.txt").read_bytes() == b"mod"
        snapshot = status(client, urls)
        assert snapshot["phase"] == "Copying files to destination"
        assert snapshot["completed"] == 3 and snapshot["total"] == 6
        assert cancel(client, urls)["cancel_requested"]
    finally:
        proceed.set()
    result = terminal(client, urls)
    assert not (destination / "b.txt").exists()
    if rollback_fails:
        assert result["state"] == "failed" and "Recovery required" in result["message"]
        record = service.list()[project.id]
        assert record.state == DeploymentState.RECOVERY
        monkeypatch.setattr(deployment_files, "_replace", original)
        service.remove(project.id, record.id)
    else:
        assert result["state"] == "cancelled" and "Original files restored" in result["message"]
        assert service.list() == {}
    assert (destination / "a.txt").read_bytes() == b"original"


def test_cancel_commit_boundary() -> None:
    job = JobControl(uuid4())
    job.cancel()
    with pytest.raises(DeploymentCancelled):
        job.commit()
    fresh = JobControl(uuid4())
    fresh.commit()
    assert not fresh.cancel().cancel_requested
    fresh.checkpoint()
