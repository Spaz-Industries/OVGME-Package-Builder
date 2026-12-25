from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any, cast
from uuid import UUID, uuid4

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


def start_removal(client: FlaskClient, project: Project, identity: UUID) -> dict[str, str]:
    response = client.post(
        f"/projects/{project.id}/undeploy",
        data={"confirm": "yes", "deployment_id": str(identity)},
        headers={**HEADERS, "X-CSRF-Token": token(client)},
    )
    assert response.status_code == 202
    return cast(dict[str, str], response.json)


def test_async_removal_success_and_stale_id(setup_job: Setup) -> None:
    client, destination, project, service = setup_job
    service.deploy(project.id, project.revision)
    record = service.list()[project.id]
    assert terminal(client, start_removal(client, project, uuid4()))["state"] == "failed"
    urls = start_removal(client, project, record.id)
    result = terminal(client, urls)
    assert result["state"] == "succeeded" and result["operation"] == "remove"
    assert not result["can_cancel"]
    assert service.list() == {}
    assert (destination / "a.txt").read_bytes() == b"original"
    assert not (destination / "b.txt").exists()


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_cancel_removal_after_restore(
    setup_job: Setup, monkeypatch: pytest.MonkeyPatch, rollback_fails: bool
) -> None:
    client, destination, project, service = setup_job
    service.deploy(project.id, project.revision)
    record = service.list()[project.id]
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
            raise OSError("Injected cancellation rollback failure")
        original(source, root, relative, expected, progress, expected_size)
        if progress is not NO_PROGRESS and relative == "a.txt":
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(deployment_files, "_replace", pause)
    urls = start_removal(client, project, record.id)
    try:
        assert entered.wait(5)
        assert (destination / "a.txt").read_bytes() == b"original"
        state = status(client, urls)
        assert state["phase"] == "Restoring original files"
        assert state["completed"] == state["total"] == 8
        assert state["operation"] == "remove" and state["can_cancel"]
        assert b"Removal in progress" in client.get("/").data
        response = client.post(
            f"/projects/{project.id}/deploy",
            data={"confirm": "yes", "revision": project.revision},
            headers={**HEADERS, "X-CSRF-Token": token(client)},
        )
        assert response.status_code == 409
        assert cancel(client, urls)["cancel_requested"]
    finally:
        proceed.set()
    result = terminal(client, urls)
    if rollback_fails:
        assert result["state"] == "failed" and "Recovery required" in result["message"]
        assert service.list()[project.id].state == DeploymentState.RECOVERY
        monkeypatch.setattr(deployment_files, "_replace", original)
        service.remove(project.id, record.id)
    else:
        assert result["state"] == "cancelled" and service.list()[project.id] == record
        assert (destination / "a.txt").read_bytes() == b"mod"
        assert (destination / "b.txt").read_bytes() == b"new"


def test_cancel_removal_after_deletion(setup_job: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    client, destination, project, service = setup_job
    service.deploy(project.id, project.revision)
    record = service.list()[project.id]
    entered, proceed = Event(), Event()
    original = JobControl.advance

    def pause(job: JobControl, amount: int) -> None:
        original(job, amount)
        if job.snapshot().unit == "items" and not entered.is_set():
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(JobControl, "advance", pause)
    urls = start_removal(client, project, record.id)
    try:
        assert entered.wait(5)
        state = status(client, urls)
        assert state["unit"] == "items" and state["completed"] == 1
        assert not (destination / "b.txt").exists()
        assert cancel(client, urls)["cancel_requested"]
    finally:
        proceed.set()
    assert terminal(client, urls)["state"] == "cancelled"
    assert service.list()[project.id] == record
    assert (destination / "a.txt").read_bytes() == b"mod"
    assert (destination / "b.txt").read_bytes() == b"new"


def test_cancel_removal_recreates_only_removed_folders(
    setup_job: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, destination, project, service = setup_job
    projects = cast(ProjectService, client.application.extensions["ovgme_projects"])
    project = projects.add_file(project.id, project.revision, "Tree/Child/file", BytesIO(b"x"), 1)
    project = projects.create_folder(project.id, project.revision, "Empty")
    service.deploy(project.id, project.revision)
    record = service.list()[project.id]
    entered, proceed = Event(), Event()
    original = JobControl.advance

    def pause(job: JobControl, amount: int) -> None:
        original(job, amount)
        state = job.snapshot()
        if state.unit == "items" and state.completed == state.total:
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(JobControl, "advance", pause)
    urls = start_removal(client, project, record.id)
    try:
        assert entered.wait(5)
        assert not (destination / "Tree").exists()
        assert not (destination / "Empty").exists()
        assert status(client, urls)["completed"] == status(client, urls)["total"]
        assert cancel(client, urls)["cancel_requested"]
    finally:
        proceed.set()
    assert terminal(client, urls)["state"] == "cancelled"
    assert service.list()[project.id] == record
    assert (destination / "Tree/Child/file").read_bytes() == b"x"
    assert (destination / "Empty").is_dir()
    assert (destination / "a.txt").read_bytes() == b"mod"


def test_cancel_recovery_removal_preserves_earlier_restoration(
    setup_job: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ovgme_builder.domain.paths import PackageError

    client, destination, project, service = setup_job
    service.deploy(project.id, project.revision)
    record = service.list()[project.id]
    original_unlink = Path.unlink

    def fail_delete(path: Path, missing_ok: bool = False) -> None:
        if path == destination / "b.txt":
            raise OSError("Injected removal failure")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_delete)
    with pytest.raises(PackageError, match="Backups retained"):
        service.remove(project.id, record.id)
    assert service.list()[project.id].state == DeploymentState.RECOVERY
    assert (destination / "a.txt").read_bytes() == b"original"
    monkeypatch.setattr(Path, "unlink", original_unlink)
    entered, proceed = Event(), Event()
    original = JobControl.advance

    def pause(job: JobControl, amount: int) -> None:
        original(job, amount)
        if job.snapshot().unit == "items":
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(JobControl, "advance", pause)
    urls = start_removal(client, project, record.id)
    try:
        assert entered.wait(5)
        assert not (destination / "b.txt").exists()
        assert cancel(client, urls)["cancel_requested"]
    finally:
        proceed.set()
    result = terminal(client, urls)
    assert result["state"] == "cancelled" and "Recovery still required" in result["message"]
    assert service.list()[project.id].state == DeploymentState.RECOVERY
    assert (destination / "a.txt").read_bytes() == b"original"
    assert (destination / "b.txt").read_bytes() == b"new"
    service.remove(project.id, record.id)
    assert service.list() == {}


def test_removal_preflight_cancel_does_not_change_installation(
    setup_job: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, destination, project, service = setup_job
    service.deploy(project.id, project.revision)
    record = service.list()[project.id]
    entered, proceed = Event(), Event()
    original = JobControl.file

    def pause(job: JobControl, relative: str) -> None:
        original(job, relative)
        if not entered.is_set():
            entered.set()
            assert proceed.wait(10)

    monkeypatch.setattr(JobControl, "file", pause)
    urls = start_removal(client, project, record.id)
    try:
        assert entered.wait(5)
        assert status(client, urls)["phase"] == "Verifying installed files and backups"
        assert cancel(client, urls)["cancel_requested"]
    finally:
        proceed.set()
    assert terminal(client, urls)["state"] == "cancelled"
    assert service.list()[project.id] == record
    assert (destination / "a.txt").read_bytes() == b"mod"
    assert (destination / "b.txt").read_bytes() == b"new"


def test_async_deploy_rejects_stale_review(setup_job: Setup) -> None:
    client, destination, project, service = setup_job
    review = client.post(
        f"/projects/{project.id}/comparison",
        data={"revision": project.revision},
        headers={**HEADERS, "X-CSRF-Token": token(client)},
    )
    assert review.status_code == 200
    (destination / "a.txt").write_bytes(b"external")
    response = client.post(
        f"/projects/{project.id}/deploy",
        data={
            "confirm": "yes",
            "revision": project.revision,
            "review_token": review.get_json()["token"],
        },
        headers={**HEADERS, "X-CSRF-Token": token(client)},
    )
    assert response.status_code == 202
    result = terminal(client, response.get_json())
    assert result["state"] == "failed"
    assert service.list() == {}
    assert (destination / "a.txt").read_bytes() == b"external"
    assert not (destination / "b.txt").exists()


def test_reviewed_removal_job(setup_job: Setup) -> None:
    import json

    client, root, project, service = setup_job
    service.deploy(project.id, project.revision)
    item = service.list()[project.id]
    a, b = root / "a.txt", root / "b.txt"
    a.write_bytes(b"external replacement")
    b.write_bytes(b"external addition")
    (root / "unrelated.txt").write_bytes(b"keep")
    review = service.removal_review(project.id, item.id)
    assert [(c.path, c.missing, c.restores_original) for c in review.conflicts] == [
        ("a.txt", False, True),
        ("b.txt", False, False),
    ]
    route = f"/projects/{project.id}"
    assert b"Review conflicts" in client.get("/").data
    response = client.get(f"{route}/removal-review/{item.id}")
    assert response.status_code == 200
    assert b"Back up changes and remove" in response.data
    assert review.token.encode() in response.data
    b.write_bytes(b"later edit")
    form = {"confirm": "yes", "deployment_id": str(item.id), "removal_review": review.token}
    headers = {**HEADERS, "X-CSRF-Token": token(client)}
    response = client.post(route + "/undeploy", data=form, headers=headers)
    assert response.status_code == 202
    assert terminal(client, cast(dict[str, str], response.json))["state"] == "failed"
    assert a.read_bytes() == b"external replacement"
    assert b.read_bytes() == b"later edit"
    assert service.list()[project.id].state == DeploymentState.DEPLOYED
    form["removal_review"] = service.removal_review(project.id, item.id).token
    response = client.post(route + "/undeploy", data=form, headers=headers)
    assert response.status_code == 202
    result = terminal(client, cast(dict[str, str], response.json))
    assert result["state"] == "succeeded", result
    recovery = Path(result["recovery_path"])
    assert (recovery / "files/a.txt").read_bytes() == b"external replacement"
    assert (recovery / "files/b.txt").read_bytes() == b"later edit"
    manifest = json.loads((recovery / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["deployment_id"] == item.id.hex
    assert a.read_bytes() == b"original"
    assert not b.exists()
    assert (root / "unrelated.txt").read_bytes() == b"keep"
    assert service.list() == {}
    service.deploy(project.id, project.revision)
    service.remove(project.id, service.list()[project.id].id)
    assert (recovery / "files/b.txt").read_bytes() == b"later edit"


def test_reviewed_removal_cancel_preserves_external_bytes(setup_job: Setup) -> None:
    client, root, project, service = setup_job
    service.deploy(project.id, project.revision)
    item = service.list()[project.id]
    (root / "a.txt").write_bytes(b"changed")
    (root / "b.txt").write_bytes(b"also changed")
    review = service.removal_review(project.id, item.id)

    class CancelAtCommit(DeploymentProgress):
        def commit(self) -> None:
            raise DeploymentCancelled("Cancelled")

    from ovgme_builder.domain.paths import PackageError

    with pytest.raises(DeploymentCancelled, match="Previous file state restored"):
        service.remove(project.id, item.id, CancelAtCommit(), expected_review=review.token)
    assert (root / "a.txt").read_bytes() == b"changed"
    assert (root / "b.txt").read_bytes() == b"also changed"
    assert service.list()[project.id].state == DeploymentState.DEPLOYED
    with pytest.raises(PackageError, match="changed outside"):
        service.remove(project.id, item.id)
    response = client.post(
        f"/projects/{project.id}/undeploy",
        data={"confirm": "yes", "deployment_id": str(item.id), "removal_review": review.token},
        headers={"X-CSRF-Token": token(client)},
    )
    assert response.status_code == 303
    assert service.list() == {}
