"""Phase 4: Explicit migration of existing packages and safe re-deployment."""

import json
from io import BytesIO
from pathlib import Path
from sqlite3 import connect
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient
from test_merge import archive
from test_schema_lifecycle import (
    PREFIX,
    SCHEMA,
    deployments,
    layout_data,
    private,
    project_id,
    review_token,
    service,
)
from test_web_editor import new_project, token

from ovgme_builder import create_app
from ovgme_builder.domain.deployment import DeploymentState
from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True}).test_client()


def import_legacy_ovgme(client: FlaskClient, tmp_path: Path, root: Path) -> str:
    """Import a legacy OvGME ZIP whose payload is an unwrapped aircraft folder."""
    zip_path = tmp_path / "Jet.zip"
    zip_path.write_bytes(archive({"Jet/Jet/entry.lua": b"legacy-mod"}).getvalue())
    project = service(client).import_archive(
        zip_path,
        TargetProfile.SAVED_GAMES,
        destination=DestinationDetails("DCS Saved Games", str(root)),
    )
    return f"/projects/{project.id}"


def test_deployed_legacy_project_migration_keeps_journal_authoritative_and_redeploy_safe(
    client: FlaskClient, tmp_path: Path
) -> None:
    root = tmp_path / "saved_games"
    (root / "Jet").mkdir(parents=True)
    preexisting = root / "Jet" / "entry.lua"
    preexisting.write_bytes(b"preexisting-file")

    csrf = token(client)
    url = import_legacy_ovgme(client, tmp_path, root)
    pid = project_id(url)
    projects = service(client)
    deploy = deployments(client)

    # Deploy legacy revision 1 (unwrapped Jet/entry.lua).
    initial_rev = projects.get(pid).revision
    review = deploy.preview(pid, initial_rev)
    deploy.deploy(pid, initial_rev, expected_review=review.token)
    assert preexisting.read_bytes() == b"legacy-mod"
    assert not (root / PREFIX / "entry.lua").exists()
    journal = deploy.list()[pid]
    assert journal.revision == initial_rev

    # Layout page shows active deployment guidance while deployed.
    page = client.get(url + "/layout")
    assert page.status_code == 200
    assert b"Active deployment" in page.data
    assert b"Review removal conflicts" in page.data

    # Preview and apply explicit migration while revision 1 is still deployed.
    data = layout_data(csrf, initial_rev, "/ => Mods/aircraft")
    preview = client.post(url + "/layout/preview", data=data)
    assert preview.status_code == 200
    assert b"Jet/Mods/aircraft/Jet/entry.lua" in preview.data
    apply = client.post(
        url + "/layout/apply",
        data={**data, "confirm": "yes", "review_token": review_token(preview.data)},
        follow_redirects=True,
    )
    assert apply.status_code == 200
    assert b"Active deployment (revision 1) was not modified" in apply.data

    # Migration created a new revision without touching installed files or deployment journal.
    migrated = projects.get(pid)
    assert migrated.revision == initial_rev + 1
    assert projects.schema(pid) == SCHEMA
    assert deploy.list()[pid] == journal
    assert preexisting.read_bytes() == b"legacy-mod"
    assert not (root / PREFIX / "entry.lua").exists()

    # Provenance records active_deployment=True.
    with connect(private(client) / "projects.sqlite3") as db:
        raw_prov = db.execute(
            "SELECT provenance FROM project_revision_schemas WHERE project_id = ? AND revision = ?",
            (pid.hex, migrated.revision),
        ).fetchone()
    assert raw_prov is not None
    assert json.loads(raw_prov[0])["active_deployment"] is True

    # Dashboard and editor highlight that removal is required before re-deploying.
    assert b"Remove active deployment before deploying revision 2" in client.get("/").data
    assert b"Active deployment is revision 1" in client.get(url).data

    # Deploying or previewing the migrated revision is blocked while old deployment is active.
    with pytest.raises(PackageError, match="Remove the existing deployment first"):
        deploy.preview(pid, migrated.revision)
    with pytest.raises(PackageError, match="Remove the existing deployment first"):
        deploy.deploy(pid, migrated.revision)

    # Removing uses the authoritative original journal and restores preexisting bytes.
    deploy.remove(pid, journal.id)
    assert pid not in deploy.list()
    assert preexisting.read_bytes() == b"preexisting-file"

    # Now separately preview and deploy the migrated canonical revision.
    new_review = deploy.preview(pid, migrated.revision)
    assert PREFIX + "/entry.lua" in {row.path for row in new_review.rows}
    deploy.deploy(pid, migrated.revision, expected_review=new_review.token)
    assert (root / PREFIX / "entry.lua").read_bytes() == b"legacy-mod"
    assert preexisting.read_bytes() == b"preexisting-file"

    # Exported ZIP matches the canonical deployed tree.
    exported = client.post(
        url + "/export",
        data={"csrf_token": csrf, "revision": str(migrated.revision)},
        buffered=True,
    )
    with ZipFile(BytesIO(exported.data)) as zipped:
        assert zipped.read("Jet/" + PREFIX + "/entry.lua") == b"legacy-mod"


def test_deployed_migration_with_external_edit_uses_reviewed_removal_before_redeploy(
    client: FlaskClient, tmp_path: Path
) -> None:
    root = tmp_path / "saved_games"
    root.mkdir()
    csrf = token(client)
    url = import_legacy_ovgme(client, tmp_path, root)
    pid = project_id(url)
    projects = service(client)
    deploy = deployments(client)

    rev = projects.get(pid).revision
    review = deploy.preview(pid, rev)
    deploy.deploy(pid, rev, expected_review=review.token)
    journal = deploy.list()[pid]

    # Migrate while deployed.
    data = layout_data(csrf, rev, "/ => Mods/aircraft")
    preview = client.post(url + "/layout/preview", data=data)
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "confirm": "yes", "review_token": review_token(preview.data)},
        ).status_code
        == 303
    )
    migrated_rev = projects.get(pid).revision

    # Externally modify the installed legacy file.
    installed = root / "Jet" / "entry.lua"
    installed.write_bytes(b"user-hand-edit")

    # Unreviewed removal fails closed; reviewed removal backs up user edit and cleans up.
    with pytest.raises(PackageError, match="changed outside"):
        deploy.remove(pid, journal.id)
    removal = deploy.removal_review(pid, journal.id)
    assert len(removal.conflicts) == 1
    recovery_dir = deploy.remove(pid, journal.id, expected_review=removal.token)
    assert recovery_dir is not None
    assert (recovery_dir / "files" / "Jet" / "entry.lua").read_bytes() == b"user-hand-edit"
    assert not installed.exists()

    # Now re-deploying the migrated revision succeeds cleanly.
    new_review = deploy.preview(pid, migrated_rev)
    deploy.deploy(pid, migrated_rev, expected_review=new_review.token)
    assert (root / PREFIX / "entry.lua").read_bytes() == b"legacy-mod"


def test_migration_during_interrupted_recovery_blocks_redeploy_until_recovered(
    client: FlaskClient, tmp_path: Path
) -> None:
    root = tmp_path / "saved_games"
    root.mkdir()
    csrf = token(client)
    url = import_legacy_ovgme(client, tmp_path, root)
    pid = project_id(url)
    projects = service(client)
    deploy = deployments(client)

    rev = projects.get(pid).revision
    review = deploy.preview(pid, rev)
    deploy.deploy(pid, rev, expected_review=review.token)
    journal = deploy.list()[pid]

    # Mark deployment as interrupted (RECOVERY) in SQLite.
    with connect(private(client) / "projects.sqlite3") as db:
        db.execute(
            "UPDATE deployments SET state = ? WHERE id = ?",
            (DeploymentState.RECOVERY.value, journal.id.hex),
        )
        db.commit()

    page = client.get(url + "/layout")
    assert b"Recovery required" in page.data

    data = layout_data(csrf, rev, "/ => Mods/aircraft")
    preview = client.post(url + "/layout/preview", data=data)
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "confirm": "yes", "review_token": review_token(preview.data)},
        ).status_code
        == 303
    )
    migrated_rev = projects.get(pid).revision

    # Still blocked until recovery removal finishes.
    with pytest.raises(PackageError, match="Remove the existing deployment first"):
        deploy.deploy(pid, migrated_rev)

    deploy.remove(pid, journal.id)
    assert pid not in deploy.list()
    new_review = deploy.preview(pid, migrated_rev)
    deploy.deploy(pid, migrated_rev, expected_review=new_review.token)
    assert (root / PREFIX / "entry.lua").read_bytes() == b"legacy-mod"


def test_undeployed_canonical_migration_is_idempotent_and_non_destructive(
    client: FlaskClient,
) -> None:
    csrf = token(client)
    url = new_project(client, csrf, "Jet")
    pid = project_id(url)
    projects = service(client)
    projects.add_file(pid, 1, PREFIX + "/entry.lua", BytesIO(b"canonical"), 9)
    before = projects.get(pid)

    data = layout_data(csrf, before.revision)
    preview = client.post(url + "/layout/preview", data=data)
    assert preview.status_code == 200
    assert (
        client.post(
            url + "/layout/apply",
            data={**data, "confirm": "yes", "review_token": review_token(preview.data)},
        ).status_code
        == 303
    )
    after = projects.get(pid)
    assert after.revision == before.revision + 1
    assert after.payload_id == before.payload_id
    assert projects.schema(pid) == SCHEMA
    assert [e.path for e in projects.entries(pid) if not e.directory] == [PREFIX + "/entry.lua"]
