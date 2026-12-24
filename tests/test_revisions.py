from io import BytesIO
from pathlib import Path
from sqlite3 import IntegrityError, connect

import pytest

from ovgme_builder import create_project_service
from ovgme_builder.domain.comparison import Change
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails, ProjectNotFound, RevisionConflict

META = PackageMetadata("Demo", TargetProfile.GENERIC, "1")


def test_revision_history_comparison_restore_and_cleanup(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    original = service.create(META, destination=DestinationDetails("Original", "old"))
    saved = service.add_file(original.id, 1, "a.txt", BytesIO(b"old"), 3)
    saved = service.add_file(saved.id, saved.revision, "same.txt", BytesIO(b"same"), 4)
    saved = service.create_folder(saved.id, saved.revision, "folder")
    saved = service.add_file(saved.id, saved.revision, "gone.txt", BytesIO(b"x"), 1)
    changed = service.delete_entry(saved.id, saved.revision, "a.txt")
    changed = service.add_file(changed.id, changed.revision, "a.txt", BytesIO(b"new"), 3)
    changed = service.delete_entry(changed.id, changed.revision, "gone.txt")
    changed = service.delete_entry(changed.id, changed.revision, "folder")
    changed = service.add_file(changed.id, changed.revision, "folder", BytesIO(b"x"), 1)
    changed = service.add_file(changed.id, changed.revision, "added.txt", BytesIO(b"x"), 1)
    changed = service.update(
        changed.id,
        changed.revision,
        PackageMetadata("Changed", TargetProfile.GENERIC, "2"),
        destination=DestinationDetails("Current", "current"),
    )
    reopened = create_project_service(tmp_path)
    reopened.recover()
    history = reopened.history(saved.id)
    assert history.current == changed
    assert [item.revision for item in history.revisions] == list(range(changed.revision, 0, -1))
    assert not history.has_more
    comparison = reopened.compare_revision(saved.id, saved.revision)
    assert comparison.selected == saved
    assert {row.path: row.change for row in comparison.rows} == {
        "a.txt": Change.CHANGED,
        "same.txt": Change.IDENTICAL,
        "folder": Change.CHANGED,
        "gone.txt": Change.ADD,
        "added.txt": Change.REMOVE,
    }
    assert any(row.detail == "File/folder type changes" for row in comparison.rows)
    same = reopened.compare_revision(changed.id, changed.revision - 1)
    assert all(row.change == Change.IDENTICAL for row in same.rows)
    restored = reopened.restore_revision(changed.id, changed.revision, saved.revision)
    assert restored.revision == changed.revision + 1
    assert restored.payload_id == saved.payload_id
    assert restored.metadata == saved.metadata
    assert restored.destination == changed.destination
    assert reopened.entries(restored.id) == reopened.preview(restored.id).entries
    assert reopened.history(restored.id).revisions[1] == changed
    with pytest.raises(RevisionConflict):
        reopened.restore_revision(restored.id, changed.revision, saved.revision)
    with pytest.raises(PackageError, match="previous"):
        reopened.restore_revision(restored.id, restored.revision, restored.revision)
    with pytest.raises(ProjectNotFound):
        reopened.compare_revision(restored.id, 999)
    with pytest.raises(ProjectNotFound):
        reopened.compare_revision(restored.id, 2**64)
    with pytest.raises(ProjectNotFound):
        reopened.restore_revision(restored.id, restored.revision, 999)
    other = reopened.duplicate(restored.id, restored.revision)
    assert reopened.history(other.id).revisions == (other,)
    assert other.payload_id != restored.payload_id
    reopened.delete(restored.id, restored.revision)
    with pytest.raises(ProjectNotFound):
        reopened.history(restored.id)
    assert len(list((tmp_path / "payloads").iterdir())) == 1


def test_revision_metadata_shares_payload_and_history_paginates(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = service.create(META)
    for _ in range(52):
        project = service.update(project.id, project.revision, META)
    page = service.history(project.id)
    assert len(page.revisions) == 50 and page.has_more
    assert page.revisions[0] == project
    next_page = service.history(project.id, 50)
    assert [item.revision for item in next_page.revisions] == [3, 2, 1]
    assert not next_page.has_more
    assert len(list((tmp_path / "payloads").iterdir())) == 1
    with pytest.raises(PackageError, match="Invalid history"):
        service.history(project.id, -1)


def test_history_insert_failure_rolls_back_current_and_staged_snapshot(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = service.create(META)
    with connect(tmp_path / "projects.sqlite3") as db:
        db.execute(
            "CREATE TRIGGER reject_history BEFORE INSERT ON project_revisions "
            "BEGIN SELECT RAISE(ABORT, 'history failed'); END"
        )
    with pytest.raises(IntegrityError):
        service.add_file(project.id, 1, "never.txt", BytesIO(b"x"), 1)
    assert service.history(project.id).revisions == (project,)
    assert len(list((tmp_path / "payloads").iterdir())) == 1


def test_v3_upgrade_keeps_only_available_baseline(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = service.create(META)
    project = service.add_file(project.id, 1, "a.txt", BytesIO(b"old"), 3)
    with connect(tmp_path / "projects.sqlite3") as db:
        db.execute("DROP TABLE project_revision_schemas")
        db.execute("DROP TABLE package_schemas")
        db.execute("DROP TABLE package_templates")
        db.execute("DROP TABLE project_revisions")
        db.execute("PRAGMA user_version = 3")
    reopened = create_project_service(tmp_path)
    reopened.recover()
    assert reopened.history(project.id).revisions == (project,)
    assert reopened.entries(project.id)[0].path == "a.txt"
    with pytest.raises(ProjectNotFound):
        reopened.compare_revision(project.id, 1)
    with connect(tmp_path / "projects.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 7
