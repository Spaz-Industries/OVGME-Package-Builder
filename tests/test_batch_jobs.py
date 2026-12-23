from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from test_web_editor import token

from ovgme_builder import create_app, create_project_service
from ovgme_builder.application import batch_jobs
from ovgme_builder.application.batch_jobs import BatchJobs, BatchSnapshot
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import Project, ProjectNotFound, RevisionConflict

META = PackageMetadata("Same Name", TargetProfile.GENERIC, "1.0")


def populated(service: ProjectService, data: bytes = b"hello") -> Project:
    project = service.create(META)
    return service.add_file(project.id, project.revision, "Mods/a.txt", BytesIO(data), len(data))


def selection(*projects: Project) -> list[str]:
    return [f"{project.id}:{project.revision}" for project in projects]


def completed(jobs: BatchJobs, preview: BatchSnapshot) -> BatchSnapshot:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        status = jobs.status("owner", preview.id)
        if status.state == "complete":
            return status
        sleep(0.01)
    raise AssertionError("Batch did not finish")


def test_export_separate_outputs_and_stale_blocked(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    first = populated(service, b"first")
    second = populated(service, b"second")
    stale = populated(service)
    empty = service.create(META)
    jobs = BatchJobs(service, 4_000_000_000)
    preview = jobs.preview("owner", "export", selection(first, second, stale, empty))
    assert [i.status for i in preview.items] == ["ready", "ready", "ready", "blocked"]
    service.update(stale.id, stale.revision, META)
    with pytest.raises(ProjectNotFound):
        jobs.status("different", preview.id)
    with pytest.raises(RevisionConflict):
        jobs.preview("owner", "export", selection(first))
    jobs.start("owner", preview.id)
    with pytest.raises(RevisionConflict):
        jobs.start("owner", preview.id)
    result = completed(jobs, preview)
    assert [i.status for i in result.items] == ["succeeded", "succeeded", "failed", "skipped"]
    one = jobs.acquire_download("owner", preview.id, first.id)
    two = jobs.acquire_download("owner", preview.id, second.id)
    assert one.name == two.name == META.filename and one.parent != two.parent
    for path, payload in ((one, b"first"), (two, b"second")):
        with ZipFile(path) as archive:
            assert archive.read("Same Name/Mods/a.txt") == payload
    with pytest.raises(ProjectNotFound):
        jobs.acquire_download("owner", preview.id, empty.id)
    with pytest.raises(RevisionConflict):
        jobs.discard("owner", preview.id)
    jobs.release_download("owner", preview.id)
    jobs.release_download("owner", preview.id)
    jobs.discard("owner", preview.id)
    assert not one.exists() and not two.exists()
    assert jobs.current("owner") is None
    assert len(service.list()) == 4


def test_duplicate_cancel_and_independence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = create_project_service(tmp_path)
    first, second = populated(service), service.create(META)
    jobs = BatchJobs(service, 4_000_000_000)
    preview = jobs.preview("owner", "duplicate", selection(first, second))
    assert all(i.status == "ready" for i in preview.items)
    original = service.duplicate
    active, release = Event(), Event()

    def slow_duplicate(project_id: UUID, revision: int) -> Project:
        active.set()
        assert release.wait(5)
        return original(project_id, revision)

    monkeypatch.setattr(service, "duplicate", slow_duplicate)
    jobs.start("owner", preview.id)
    try:
        assert active.wait(5) and jobs.busy()
        with pytest.raises(RevisionConflict):
            jobs.discard("owner", preview.id)
        jobs.cancel("owner", preview.id)
    finally:
        release.set()
    result = completed(jobs, preview)
    assert [i.status for i in result.items] == ["succeeded", "canceled"]
    duplicate_id = result.items[0].duplicate_id
    assert duplicate_id is not None
    duplicate = service.get(duplicate_id)
    assert duplicate.revision == 1 and duplicate.payload_id != first.payload_id
    assert service.entries(duplicate.id) == service.entries(first.id)
    service.add_file(duplicate.id, 1, "new.txt", BytesIO(b"x"), 1)
    assert service.get(first.id) == first
    jobs.discard("owner", preview.id)
    assert service.get(duplicate.id).revision == 2


@pytest.mark.parametrize("values", [[], ["bad"], ["bad:1"], ["bad:bad"], ["x"] * 11])
def test_invalid_selection(values: list[str]) -> None:
    with pytest.raises(PackageError):
        batch_jobs.parse_selection(values)


def test_duplicate_selection_and_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = create_project_service(tmp_path)
    project = service.create(META)
    jobs = BatchJobs(service, 1000)
    with pytest.raises(PackageError):
        jobs.preview("owner", "delete", selection(project))
    with pytest.raises(PackageError):
        jobs.preview("owner", "duplicate", selection(project, project))
    preview = jobs.preview("owner", "duplicate", selection(project))
    monkeypatch.setattr(batch_jobs, "monotonic", lambda: monotonic() + 3601)
    assert jobs.current("owner") is None
    with pytest.raises(ProjectNotFound):
        jobs.status("owner", preview.id)


def test_batch_http(tmp_path: Path) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path, "TESTING": True})
    client = app.test_client()
    csrf = token(client)
    service: ProjectService = app.extensions["ovgme_projects"]
    project = populated(service)
    assert b"Review batch" in client.get("/batch").data
    data = {"operation": "export", "projects": selection(project)}
    assert client.post("/batch/preview", data=data).status_code == 403
    response = client.post("/batch/preview", data={**data, "csrf_token": csrf})
    assert response.status_code == 303 and response.location
    url = response.location
    assert b"Start batch" in client.get(url).data
    assert app.test_client().get(url).status_code == 404
    assert client.get("/batch").location == url
    assert client.post(url + "/start", data={"csrf_token": csrf}).status_code == 400
    confirm = {"csrf_token": csrf, "confirm": "yes"}
    assert client.post(url + "/start", data=confirm).status_code == 303
    assert client.post(url + "/start", data=confirm).status_code == 409
    deadline = monotonic() + 10
    while monotonic() < deadline:
        if client.get(url + "/status").get_json()["state"] == "complete":
            break
        sleep(0.01)
    assert b"Download ZIP" in client.get(url).data
    assert client.get(url + "/download/" + str(uuid4())).status_code == 404
    download = client.get(url + "/download/" + str(project.id))
    assert (
        download.status_code == 200 and "Same Name.zip" in download.headers["Content-Disposition"]
    )
    with ZipFile(BytesIO(download.data)) as archive:
        assert archive.read("Same Name/Mods/a.txt") == b"hello"
    download.close()
    assert client.post(url + "/cancel", data={"csrf_token": csrf}).status_code == 303
    assert client.post(url + "/discard", data=confirm).status_code == 303
    assert client.get(url).status_code == 404


def test_capacity_and_error_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = create_project_service(tmp_path)
    projects = [populated(service) for _ in range(4)]
    jobs = BatchJobs(service, 1000)
    preview = jobs.preview("owner", "export", selection(*projects))
    directories: list[Path] = []

    def fake_export(project_id: UUID, revision: int, output: Path) -> Path:
        directories.append(output)
        archive = output / META.filename
        archive.write_bytes(b"x" * 900)
        if project_id == projects[0].id:
            raise OSError("Disk error")
        return archive

    monkeypatch.setattr(service, "export", fake_export)
    jobs.start("owner", preview.id)
    result = completed(jobs, preview)
    assert [i.status for i in result.items] == ["failed", "succeeded", "succeeded", "skipped"]
    assert not directories[0].exists()
    assert len(directories) == 3
    jobs.discard("owner", preview.id)


def test_preview_missing_or_stale_project(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = populated(service)
    jobs = BatchJobs(service, 1000)
    preview = jobs.preview("owner", "duplicate", [f"{project.id}:1", f"{uuid4()}:1"])
    assert all(item.status == "blocked" for item in preview.items)
    jobs.discard("owner", preview.id)
