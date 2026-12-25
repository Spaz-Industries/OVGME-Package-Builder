import tomllib
from io import BytesIO
from pathlib import Path
from sqlite3 import connect
from typing import cast
from uuid import uuid4
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient

from ovgme_builder import create_app, create_project_service
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.form_submissions import FormSubmissions
from ovgme_builder.application.legacy_archives import LegacyArchives
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.deployment import DeploymentState
from ovgme_builder.domain.deployment_progress import NO_PROGRESS, DeploymentProgress
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails, Project, RevisionConflict
from ovgme_builder.infrastructure import deployment_files
from ovgme_builder.infrastructure.deployment_files import DeploymentFiles
from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository

META = PackageMetadata("Example", TargetProfile.GENERIC, "1.0")


@pytest.fixture
def workspace(
    tmp_path: Path,
) -> tuple[Path, Path, ProjectService, DeploymentService, LegacyArchives]:
    private = tmp_path / "private"
    root = tmp_path / "application"
    root.mkdir()
    app = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True})
    return (
        private,
        root,
        cast(ProjectService, app.extensions["ovgme_projects"]),
        cast(DeploymentService, app.extensions["ovgme_deployments"]),
        cast(LegacyArchives, app.extensions["ovgme_legacy"]),
    )


type Workspace = tuple[Path, Path, ProjectService, DeploymentService, LegacyArchives]


def project_with_files(projects: ProjectService, root: Path, name: str = "Example") -> Project:
    project = projects.create(
        PackageMetadata(name, TargetProfile.GENERIC, "1.0"),
        destination=DestinationDetails(name, str(root)),
    )
    project = projects.add_file(
        project.id, project.revision, "Mods/original.txt", BytesIO(b"mod"), 3
    )
    project = projects.add_file(project.id, project.revision, "Mods/new.txt", BytesIO(b"new"), 3)
    return projects.create_folder(project.id, project.revision, "Empty")


def test_deploy_remove_persist_and_ignore_edits(workspace: Workspace) -> None:
    private, root, projects, deploy, _ = workspace
    (root / "Mods").mkdir()
    original = root / "Mods/original.txt"
    original.write_bytes(b"original")
    unrelated = root / "Mods/unrelated.txt"
    unrelated.write_bytes(b"unrelated")
    project = project_with_files(projects, root)
    deploy.deploy(project.id, project.revision)
    assert original.read_bytes() == b"mod"
    assert (root / "Mods/new.txt").read_bytes() == b"new"
    assert (root / "Empty").is_dir()
    assert not (root / "VERSION.txt").exists()
    assert not (root / "Example").exists()
    record = deploy.list()[project.id]
    assert record.version == "1.0" and record.revision == project.revision
    assert record.state == DeploymentState.DEPLOYED
    with pytest.raises(PackageError, match="Remove"):
        projects.delete(project.id, project.revision)
    with pytest.raises(PackageError, match="Remove"):
        deploy.deploy(project.id, project.revision)
    changed = projects.update(
        project.id,
        project.revision,
        PackageMetadata("Changed", TargetProfile.GENERIC, "2"),
        destination=DestinationDetails("New root", str(private)),
    )
    copy = projects.duplicate(changed.id, changed.revision)
    app = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True})
    service = cast(DeploymentService, app.extensions["ovgme_deployments"])
    assert service.list() == {project.id: record}
    assert copy.id not in service.list()
    service.remove(project.id, record.id)
    assert original.read_bytes() == b"original"
    assert unrelated.read_bytes() == b"unrelated"
    assert not (root / "Mods/new.txt").exists()
    assert not (root / "Empty").exists()
    assert service.list() == {}
    assert not list((private / "deployments").iterdir())
    projects.delete(project.id, changed.revision)


def test_external_change_blocks_entire_removal(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    project = project_with_files(projects, root)
    deploy.deploy(project.id, project.revision)
    record = deploy.list()[project.id]
    (root / "Mods/new.txt").write_bytes(b"foreign")
    with pytest.raises(PackageError, match="changed outside"):
        deploy.remove(project.id, record.id)
    assert (root / "Mods/original.txt").read_bytes() == b"mod"
    assert (root / "Mods/new.txt").read_bytes() == b"foreign"
    (root / "Mods/new.txt").write_bytes(b"new")
    (root / "Empty/foreign.txt").write_bytes(b"keep")
    deploy.remove(project.id, record.id)
    assert not (root / "Mods").exists()
    assert (root / "Empty/foreign.txt").read_bytes() == b"keep"


def test_overlap_and_disjoint_mods(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    first = project_with_files(projects, root)
    deploy.deploy(first.id, first.revision)
    second = project_with_files(projects, root, "Second")
    with pytest.raises(PackageError, match="conflicts"):
        deploy.deploy(second.id, second.revision)
    third = projects.create(META, destination=DestinationDetails(root=str(root)))
    third = projects.add_file(third.id, 1, "Mods/unique.txt", BytesIO(b"x"), 1)
    deploy.deploy(third.id, third.revision)
    deploy.remove(first.id, deploy.list()[first.id].id)
    assert (root / "Mods/unique.txt").read_bytes() == b"x"
    deploy.remove(third.id, deploy.list()[third.id].id)
    assert not (root / "Mods/unique.txt").exists()


@pytest.mark.parametrize("bad_root", ["", "relative", "missing", "private", "archive"])
def test_root_checks(workspace: Workspace, bad_root: str) -> None:
    private, root, projects, deploy, legacy = workspace
    archive = root.parent / "archives"
    archive.mkdir()
    legacy.configure(str(archive))
    selected = {
        "": "",
        "relative": "relative",
        "missing": str(root / "nonexistent"),
        "private": str(private),
        "archive": str(archive),
    }[bad_root]
    project = projects.create(META, destination=DestinationDetails(root=selected or None))
    project = projects.add_file(project.id, 1, "test", BytesIO(b"x"), 1)
    with pytest.raises(PackageError):
        deploy.deploy(project.id, project.revision)
    assert not deploy.list()


@pytest.mark.parametrize("kind", ["case", "folder", "parent", "link", "hardlink"])
def test_unsafe_destination_entries(workspace: Workspace, kind: str) -> None:
    private, root, projects, deploy, _ = workspace
    project = project_with_files(projects, root)
    mods = root / "Mods"
    if kind == "case":
        (root / "mods").mkdir()
    elif kind == "parent":
        mods.write_bytes(b"unchanged")
    else:
        mods.mkdir()
        target = mods / "new.txt"
        if kind == "folder":
            target.mkdir()
        else:
            outside = root.parent / "outside.txt"
            outside.write_bytes(b"outside")
            try:
                if kind == "link":
                    target.symlink_to(outside)
                else:
                    target.hardlink_to(outside)
            except OSError:
                pytest.skip("Link creation unavailable")
    with pytest.raises(PackageError):
        deploy.deploy(project.id, project.revision)
    assert not deploy.list()
    assert not list((private / "deployments").iterdir())


def test_failed_install_restores_originals(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, root, projects, deploy, _ = workspace
    (root / "Mods").mkdir()
    (root / "Mods/original.txt").write_bytes(b"original")
    project = project_with_files(projects, root)
    original_replace = deployment_files._replace

    def fail(
        source: Path,
        base: Path,
        relative: str,
        expected: str | None,
        progress: DeploymentProgress = NO_PROGRESS,
        expected_size: int | None = None,
    ) -> None:
        if relative == "Mods/original.txt":
            raise OSError("injected")
        original_replace(source, base, relative, expected, progress, expected_size)

    monkeypatch.setattr(deployment_files, "_replace", fail)
    with pytest.raises(PackageError, match="Original files restored"):
        deploy.deploy(project.id, project.revision)
    assert not deploy.list()
    assert (root / "Mods/original.txt").read_bytes() == b"original"
    assert not (root / "Mods/new.txt").exists()


def test_interrupted_deployment_and_retry(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    private, root, projects, deploy, _ = workspace
    project = project_with_files(projects, root)
    original = DeploymentFiles.apply

    def crash(self: DeploymentFiles, item: object, progress: DeploymentProgress) -> None:
        from ovgme_builder.domain.deployment import Deployment

        original(self, cast(Deployment, item), progress)
        raise KeyboardInterrupt()

    monkeypatch.setattr(DeploymentFiles, "apply", crash)
    with pytest.raises(KeyboardInterrupt):
        deploy.deploy(project.id, project.revision)
    record = deploy.list()[project.id]
    assert record.state == DeploymentState.DEPLOYING
    assert (root / "Mods/new.txt").exists()
    app = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True})
    restarted = cast(DeploymentService, app.extensions["ovgme_deployments"])
    restarted.remove(project.id, record.id)
    assert not (root / "Mods").exists()
    assert restarted.list() == {}


def test_failed_removal_retains_backup(
    workspace: Workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private, root, projects, deploy, _ = workspace
    (root / "Mods").mkdir()
    (root / "Mods/original.txt").write_bytes(b"orig")
    project = project_with_files(projects, root)
    deploy.deploy(project.id, project.revision)
    item = deploy.list()[project.id]
    original_replace = deployment_files._replace

    def fail(*args: object) -> None:
        raise OSError("injected")

    monkeypatch.setattr(deployment_files, "_replace", fail)
    with pytest.raises(PackageError, match="Backups retained"):
        deploy.remove(project.id, item.id)
    assert deploy.list()[project.id].state == DeploymentState.RECOVERY
    assert (private / "deployments" / item.id.hex / "original/1").read_bytes() == b"orig"
    monkeypatch.setattr(deployment_files, "_replace", original_replace)
    deploy.remove(project.id, item.id)
    assert (root / "Mods/original.txt").read_bytes() == b"orig"


def test_corrupt_backup_stale_revision_and_nested_root(workspace: Workspace) -> None:
    private, root, projects, deploy, legacy = workspace
    (root / "Mods").mkdir()
    (root / "Mods/original.txt").write_bytes(b"orig")
    project = project_with_files(projects, root)
    with pytest.raises(RevisionConflict):
        deploy.deploy(project.id, 1)
    deploy.deploy(project.id, project.revision)
    item = deploy.list()[project.id]
    with pytest.raises(RevisionConflict):
        deploy.remove(project.id, uuid4())
    backup = private / "deployments" / item.id.hex / "original/1"
    backup.write_bytes(b"bad")
    with pytest.raises(PackageError, match="backup is damaged"):
        deploy.remove(project.id, item.id)
    assert (root / "Mods/new.txt").exists()
    nested = projects.create(META, destination=DestinationDetails(root=str(root / "Mods")))
    nested = projects.add_file(nested.id, 1, "nested", BytesIO(b"x"), 1)
    with pytest.raises(PackageError, match="Nested"):
        deploy.deploy(nested.id, nested.revision)
    with pytest.raises(PackageError, match="overlaps"):
        legacy.configure(str(root))


def make_archive(path: Path, name: str = "Legacy") -> None:
    with ZipFile(path, "w") as archive:
        archive.writestr(name + "/file.txt", b"data")
        archive.writestr("VERSION.txt", "1.0.0.0")


def test_archive_library(workspace: Workspace) -> None:
    private, root, projects, _, legacy = workspace
    assert legacy.list() == ()
    with pytest.raises(PackageError):
        legacy.configure(str(private))
    archive = root / "Example.ZIP"
    make_archive(archive, "Example")
    original = archive.read_bytes()
    (root / "note.txt").write_text("not zip")
    (root / "folder.zip").mkdir()
    legacy.configure(str(root))
    assert [item.name for item in legacy.list()] == ["Example.ZIP"]
    app = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True})
    restored = cast(LegacyArchives, app.extensions["ovgme_legacy"])
    assert restored.configured() == str(root.resolve())
    imported = restored.import_one("Example.ZIP", TargetProfile.GENERIC, DestinationDetails())
    assert imported.metadata.version == "1.0.0.0"
    assert projects.entries(imported.id)[0].path == "file.txt"
    assert archive.read_bytes() == original
    for name in ("../Example.ZIP", "missing.zip", "folder.zip", "note.txt"):
        with pytest.raises(PackageError):
            restored.import_one(name, TargetProfile.GENERIC, DestinationDetails())
    restored.configure("")
    assert restored.list() == ()


def csrf(client: FlaskClient) -> str:
    client.get("/")
    with client.session_transaction() as session:
        return cast(str, session["csrf_token"])


def issue(client: FlaskClient, owner: str) -> str:
    submissions: FormSubmissions = client.application.extensions["ovgme_form_submissions"]
    return submissions.issue(owner, "/legacy/import")


def test_menu_about_import_and_dashboard_actions(workspace: Workspace) -> None:
    private, root, projects, deploy, _ = workspace
    legacy = root.parent / "old packages"
    legacy.mkdir()
    make_archive(legacy / "One.zip", "One")
    make_archive(legacy / "Two.zip", "Two")
    (legacy / "Bad.zip").write_bytes(b"invalid")
    client = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True}).test_client()
    token = csrf(client)
    assert b"Legacy package library" in client.get("/").data
    version = tomllib.loads(
        (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    assert f"Version {version} ".encode() in client.get("/about").data
    assert client.get("/legacy").status_code == 200
    assert (
        client.post(
            "/legacy/settings", data={"csrf_token": token, "directory": str(legacy)}
        ).status_code
        == 303
    )
    assert b"One.zip" in client.get("/legacy").data
    result = client.post(
        "/legacy/import",
        data={
            "archives": ["One.zip", "Bad.zip", "Two.zip"],
            "submission_id": issue(client, token),
            "library_root": str(legacy.resolve()),
            "target": "generic",
            "destination_root": str(root),
            "csrf_token": token,
        },
        follow_redirects=True,
    )
    assert b"Imported One" in result.data and b"Imported Two" in result.data
    assert b"Could not import Bad.zip" in result.data
    project = next(item for item in projects.list() if item.metadata.name == "One")
    route = f"/projects/{project.id}"
    assert b"Not deployed" in client.get("/").data
    assert (
        client.post(route + "/deploy", data={"csrf_token": token, "revision": 1}).status_code == 400
    )
    assert (
        client.post(
            route + "/deploy",
            data={
                "csrf_token": token,
                "revision": 1,
                "confirm": "yes",
            },
            follow_redirects=True,
        ).status_code
        == 200
    )
    assert b"Deployed" in client.get("/").data
    assert deploy.list()[project.id].state == DeploymentState.DEPLOYED
    item = deploy.list()[project.id]
    assert (
        client.post(route + "/undeploy", data={"csrf_token": token, "confirm": "yes"}).status_code
        == 400
    )
    assert (
        client.post(
            route + "/undeploy",
            data={
                "csrf_token": token,
                "confirm": "yes",
                "deployment_id": str(item.id),
            },
        ).status_code
        == 303
    )
    assert not (root / "file.txt").exists()


def test_v2_upgrade_preserves_existing_project(tmp_path: Path) -> None:
    projects = create_project_service(tmp_path)
    project = projects.create(META)
    with connect(tmp_path / "projects.sqlite3") as db:
        db.execute("DROP TABLE project_revision_schemas")
        db.execute("DROP TABLE package_schemas")
        db.execute("DROP TABLE package_templates")
        db.execute("DROP TABLE project_revisions")
        db.execute("DROP TABLE deployments")
        db.execute("DROP TABLE settings")
        db.execute("PRAGMA user_version = 2")
    repository = SQLiteProjectRepository(tmp_path / "projects.sqlite3")
    with repository.transaction() as records:
        assert records.get(project.id) == project
        assert records.list_deployments() == ()
        assert records.setting("legacy_archive_directory") == ""


def test_replaced_root_cannot_be_removed(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    project = project_with_files(projects, root)
    deploy.deploy(project.id, project.revision)
    item = deploy.list()[project.id]
    moved = root.with_name("moved")
    root.rename(moved)
    root.mkdir()
    with pytest.raises(PackageError, match="replaced"):
        deploy.remove(project.id, item.id)
    assert deploy.list()[project.id] == item
    root.rmdir()
    moved.rename(root)
    deploy.remove(project.id, item.id)


def test_library_stale_selection_and_inaccessible_directory(workspace: Workspace) -> None:
    private, root, projects, _, legacy = workspace
    previous = root.parent / "old"
    previous.mkdir()
    make_archive(previous / "Legacy.zip")
    legacy.configure(str(previous))
    selected = legacy.configured()
    make_archive(root / "Legacy.zip")
    legacy.configure(str(root))
    with pytest.raises(RevisionConflict):
        legacy.import_one(
            "Legacy.zip",
            TargetProfile.GENERIC,
            DestinationDetails(),
            expected_directory=selected,
        )
    assert not projects.list()
    (root / "Legacy.zip").unlink()
    root.rmdir()
    client = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True}).test_client()
    assert b"Choose another directory above" in client.get("/legacy").data


def test_conflict_with_missing_owned_file(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    first = project_with_files(projects, root)
    deploy.deploy(first.id, first.revision)
    (root / "Mods/new.txt").unlink()
    second = projects.create(META, destination=DestinationDetails(root=str(root)))
    second = projects.add_file(second.id, 1, "other.txt", BytesIO(b"x"), 1)
    second = projects.create_folder(second.id, second.revision, "Mods/new.txt")
    with pytest.raises(PackageError, match="conflicts"):
        deploy.deploy(second.id, second.revision)


def test_legacy_import_highly_compressed_archive(workspace: Workspace) -> None:
    from zipfile import ZIP_DEFLATED

    private, root, projects, _, library = workspace
    archive_path = root / "Synthetic.zip"
    content = b"\0" * 2_097_152
    with ZipFile(archive_path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("Synthetic/Textures/highly-compressible.bin", content)
    original = archive_path.read_bytes()
    library.configure(str(root))
    client = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True}).test_client()
    token = csrf(client)
    response = client.post(
        "/legacy/import",
        data={
            "csrf_token": token,
            "archives": archive_path.name,
            "submission_id": issue(client, token),
            "library_root": str(root.resolve()),
            "target": "generic",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"Imported Synthetic." in response.data
    project = projects.list()[0]
    assert project.metadata.name == "Synthetic"
    assert archive_path.read_bytes() == original
    output = root / "export"
    output.mkdir()
    exported = projects.export(project.id, project.revision, output)
    with ZipFile(exported) as archive:
        assert archive.read("Synthetic/Textures/highly-compressible.bin") == content


def test_legacy_batch_import_renamed_and_descriptive_versions(workspace: Workspace) -> None:
    private, root, projects, _, library = workspace
    cases = [
        ("f-22a.zip", "f-22a", "v1.0 Beta"),
        ("F-8E Crusader-1.1.1-DCS-2.9.34-Hotfix.zip", "F-8E Crusader", "1.1.1-DCS-2.9.34-Hotfix"),
        ("F111C-20260219T080458Z-1-001.zip", "F111C", "1.2.3.4.5"),
    ]
    originals = {}
    for filename, mod, version in cases:
        path = root / filename
        with ZipFile(path, "w") as archive:
            archive.writestr(f"{mod}/UnitPayloads/test.lua", b"synthetic")
            archive.writestr("VERSION.txt", version)
        originals[path] = path.read_bytes()
    library.configure(str(root))
    client = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True}).test_client()
    owner = csrf(client)
    response = client.post(
        "/legacy/import",
        data={
            "csrf_token": owner,
            "submission_id": issue(client, owner),
            "archives": [filename for filename, _, _ in cases],
            "library_root": str(root.resolve()),
            "target": "generic",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"Could not import" not in response.data
    assert b"Used internal mod folder rather than ZIP filename" in response.data
    assert {p.metadata.name: p.metadata.version for p in projects.list()} == {
        mod: version for _, mod, version in cases
    }
    for project in projects.list():
        assert projects.entries(project.id)[-1].path == "UnitPayloads/test.lua"
    assert all(path.read_bytes() == original for path, original in originals.items())


def test_restore_revision_keeps_deployment_and_original_backup(workspace: Workspace) -> None:
    private, root, projects, deploy, _ = workspace
    (root / "Mods").mkdir()
    original = root / "Mods/original.txt"
    original.write_bytes(b"original")
    installed = project_with_files(projects, root)
    deploy.deploy(installed.id, installed.revision)
    record = deploy.list()[installed.id]
    restored = projects.restore_revision(installed.id, installed.revision, 1)
    assert restored.revision == installed.revision + 1
    assert projects.entries(restored.id) == ()
    assert original.read_bytes() == b"mod"
    assert deploy.list()[installed.id] == record
    # Existing deployment survives schema 3 migration as well.
    with connect(private / "projects.sqlite3") as db:
        db.execute("DROP TABLE project_revision_schemas")
        db.execute("DROP TABLE package_schemas")
        db.execute("DROP TABLE package_templates")
        db.execute("DROP TABLE project_revisions")
        db.execute("PRAGMA user_version = 3")
    app = create_app({"PROJECT_DATA_ROOT": private, "TESTING": True})
    service = cast(DeploymentService, app.extensions["ovgme_deployments"])
    assert service.list()[installed.id] == record
    service.remove(installed.id, record.id)
    assert original.read_bytes() == b"original"
    assert not (root / "Mods/new.txt").exists()


def test_review_missing_original_parent(workspace: Workspace) -> None:
    _, root, projects, deploy, _ = workspace
    (root / "Mods").mkdir()
    (root / "Mods/original.txt").write_bytes(b"original")
    project = project_with_files(projects, root)
    deploy.deploy(project.id, project.revision)
    item = deploy.list()[project.id]
    (root / "Mods/original.txt").unlink()
    (root / "Mods/new.txt").unlink()
    (root / "Mods").rmdir()
    review = deploy.removal_review(project.id, item.id)
    assert len(review.conflicts) == 1
    assert review.conflicts[0].missing and review.conflicts[0].restores_original
    recovery = deploy.remove(project.id, item.id, expected_review=review.token)
    assert recovery is not None and (recovery / "manifest.json").is_file()
    assert (root / "Mods/original.txt").read_bytes() == b"original"
    assert not (root / "Mods/new.txt").exists()
    assert deploy.list() == {}
