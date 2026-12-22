from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
from flask.testing import FlaskClient

from ovgme_builder import create_app
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.comparison import Change, LiveState
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails, Project, RevisionConflict


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[Path, Path, ProjectService, DeploymentService, FlaskClient]:
    private = tmp_path / "private"
    root = tmp_path / "destination"
    root.mkdir()
    app = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True})
    return (
        private,
        root,
        cast(ProjectService, app.extensions["ovgme_projects"]),
        cast(DeploymentService, app.extensions["ovgme_deployments"]),
        app.test_client(),
    )


type Workspace = tuple[Path, Path, ProjectService, DeploymentService, FlaskClient]


def add(projects: ProjectService, project: Project, path: str, data: bytes) -> Project:
    return projects.add_file(project.id, project.revision, path, BytesIO(data), len(data))


def create(projects: ProjectService, root: Path, name: str = "Example") -> Project:
    project = projects.create(
        PackageMetadata(name, TargetProfile.GENERIC, "1.0"),
        destination=DestinationDetails(name, str(root)),
    )
    for path, data in (("existing/a.txt", b"mod"), ("same.txt", b"same"), ("new.txt", b"new")):
        project = add(projects, project, path, data)
    return projects.create_folder(project.id, project.revision, "Empty")


def test_preview_is_read_only_and_matches_deployment(workspace: Workspace) -> None:
    private, root, projects, deploy, _ = workspace
    (root / "existing").mkdir()
    (root / "existing/a.txt").write_bytes(b"old")
    (root / "same.txt").write_bytes(b"same")
    project = create(projects, root)
    review = deploy.preview(project.id, project.revision)
    assert {r.path: r.change for r in review.rows} == {
        "Empty": Change.CREATE_FOLDER,
        "existing": Change.EXISTING_FOLDER,
        "existing/a.txt": Change.REPLACE,
        "same.txt": Change.IDENTICAL,
        "new.txt": Change.ADD,
    }
    assert review.token and not review.blockers
    assert deploy.list() == {}
    assert not list((private / "deployments").iterdir())
    assert (root / "existing/a.txt").read_bytes() == b"old"
    assert not (root / "new.txt").exists()
    assert not (root / "Empty").exists()
    deploy.deploy(project.id, project.revision, expected_review=review.token)
    record = deploy.list()[project.id]
    assert (root / "existing/a.txt").read_bytes() == b"mod"
    deploy.remove(project.id, record.id)
    assert (root / "existing/a.txt").read_bytes() == b"old"
    assert not (root / "new.txt").exists()


@pytest.mark.parametrize("path", ["existing/a.txt", "new.txt", "Empty"])
def test_changed_destination_invalidates_review(workspace: Workspace, path: str) -> None:
    private, root, projects, deploy, _ = workspace
    (root / "existing").mkdir()
    (root / "existing/a.txt").write_bytes(b"old")
    project = create(projects, root)
    review = deploy.preview(project.id, project.revision)
    target = root / path
    if path == "Empty":
        target.mkdir()
    else:
        target.write_bytes(b"new")
    with pytest.raises(RevisionConflict, match="changed since review"):
        deploy.deploy(project.id, project.revision, expected_review=review.token)
    assert deploy.list() == {}
    assert not list((private / "deployments").iterdir())
    if path != "Empty":
        assert target.read_bytes() == b"new"
    else:
        assert target.is_dir()


def test_conflicting_owner_blocks_review(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    first = create(projects, root, "First package")
    deploy.deploy(first.id, first.revision)
    second = create(projects, root, "Second package")
    review = deploy.preview(second.id, second.revision)
    assert review.token is None
    assert len(review.blockers) >= 3
    assert all("First package" in message for message in review.blockers)
    with pytest.raises(PackageError, match="conflicts"):
        deploy.deploy(second.id, second.revision)
    with pytest.raises(PackageError, match="Remove"):
        deploy.preview(first.id, first.revision)


def test_structural_error_and_stale_revision(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    project = create(projects, root)
    (root / "new.txt").mkdir()
    with pytest.raises(PackageError):
        deploy.preview(project.id, project.revision)
    with pytest.raises(RevisionConflict):
        deploy.preview(project.id, project.revision - 1)
    with pytest.raises(RevisionConflict):
        deploy.preview(project.id, project.revision, installed=True)
    assert deploy.list() == {}


def test_compare_current_revision_and_live_installed_files(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    project = create(projects, root)
    project = add(projects, project, "unsafe.txt", b"file")
    project = add(projects, project, "case.txt", b"case")
    deploy.deploy(project.id, project.revision)
    journal = deploy.list()
    installed_revision = project.revision
    project = projects.delete_entry(project.id, project.revision, "existing/a.txt")
    project = add(projects, project, "existing/a.txt", b"new")
    project = projects.delete_entry(project.id, project.revision, "new.txt")
    project = add(projects, project, "added.txt", b"added")
    project = projects.delete_entry(project.id, project.revision, "case.txt")
    project = add(projects, project, "CASE.txt", b"case")
    (root / "existing/a.txt").write_bytes(b"external")
    (root / "new.txt").unlink()
    (root / "unsafe.txt").unlink()
    (root / "unsafe.txt").mkdir()
    project = projects.update(
        project.id,
        project.revision,
        PackageMetadata("Example", TargetProfile.GENERIC, "2.0"),
        destination=DestinationDetails("Other", str(root.parent / "other")),
    )
    review = deploy.preview(project.id, project.revision, installed=True)
    rows = {r.path: (r.change, r.live) for r in review.rows}
    assert rows == {
        "added.txt": (Change.ADD, None),
        "existing/a.txt": (Change.CHANGED, LiveState.MODIFIED),
        "new.txt": (Change.REMOVE, LiveState.MISSING),
        "same.txt": (Change.IDENTICAL, LiveState.MATCHES),
        "unsafe.txt": (Change.IDENTICAL, LiveState.UNSAFE),
        "case.txt": (Change.CHANGED, LiveState.MATCHES),
    }
    assert review.destination_changed and review.root == str(root.resolve())
    assert review.installed_revision == installed_revision
    assert review.installed_version == "1.0" and review.version == "2.0"
    assert review.token is None and deploy.list() == journal
    assert (root / "existing/a.txt").read_bytes() == b"external"
    assert (root / "unsafe.txt").is_dir()
    assert not (root / "added.txt").exists()


def test_web_comparison_and_confirmation(workspace: Workspace) -> None:
    _, root, projects, deploy, client = workspace
    project = create(projects, root)
    route = f"/projects/{project.id}/comparison"
    client.get("/")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    headers = {"Accept": "application/json"}
    assert (
        client.post(route, data={"revision": project.revision}, headers=headers).status_code == 403
    )
    data = {"csrf_token": token, "revision": project.revision, "mode": "destination"}
    response = client.post(route, data=data, headers=headers)
    assert response.status_code == 200
    result = response.get_json()
    assert result["token"] and result["rows"]
    stale = client.post(route, data={**data, "revision": 1}, headers=headers)
    assert stale.status_code == 409
    deploy.deploy(project.id, project.revision, expected_review=result["token"])
    response = client.post(route, data={**data, "mode": "installed"}, headers=headers)
    assert response.status_code == 200
    assert response.get_json()["installed_revision"] == project.revision


def test_external_file_beyond_read_budget(tmp_path: Path) -> None:
    from ovgme_builder.domain.limits import ArchiveLimits

    root = tmp_path / "destination"
    root.mkdir()
    app = create_app(
        {
            "PROJECT_DATA_ROOT": tmp_path / "private",
            "TESTING": True,
            "ARCHIVE_LIMITS": ArchiveLimits(max_total_bytes=128),
        }
    )
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    deploy = cast(DeploymentService, app.extensions["ovgme_deployments"])
    project = create(projects, root)
    deploy.deploy(project.id, project.revision)
    (root / "new.txt").write_bytes(b"x" * 129)
    review = deploy.preview(project.id, project.revision, installed=True)
    row = next(row for row in review.rows if row.path == "new.txt")
    assert row.live == LiveState.UNSAFE and "byte limit" in row.detail
    assert not review.destination_changed
    assert (root / "new.txt").stat().st_size == 129
