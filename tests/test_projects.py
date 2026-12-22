from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from sqlite3 import IntegrityError, connect
from uuid import uuid4
from zipfile import ZipFile

import pytest

from ovgme_builder.application.packages import PackageService
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import ProjectNotFound, RevisionConflict
from ovgme_builder.infrastructure.project_storage import FileProjectStorage
from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository
from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine

META = PackageMetadata("Aircraft", TargetProfile.SAVED_GAMES, "1.2", "Description", "Author")


def service(root: Path, limits: ArchiveLimits | None = None) -> ProjectService:
    engine = ZipPackageEngine(limits)
    return ProjectService(
        SQLiteProjectRepository(root / "projects.sqlite3"),
        FileProjectStorage(root / "payloads", limits),
        PackageService(engine.preview, engine.export, engine.import_archive),
    )


def test_crud_survives_restart_and_checks_revision(tmp_path: Path) -> None:
    first = service(tmp_path)
    assert first.list() == ()
    project = first.create(META)
    assert project.revision == 1
    assert project.created_at == project.updated_at
    assert project.created_at.tzinfo is not None
    second = service(tmp_path)
    assert second.get(project.id) == project
    changed = second.update(
        project.id, 1, PackageMetadata("New name", TargetProfile.INSTALLATION, "2")
    )
    assert changed.id == project.id
    assert changed.created_at == project.created_at
    assert changed.updated_at >= project.updated_at
    assert changed.revision == 2
    assert first.list() == (changed,)
    with pytest.raises(RevisionConflict):
        first.update(project.id, 1, META)
    with pytest.raises(RevisionConflict):
        first.delete(project.id, 1)
    with pytest.raises(RevisionConflict):
        first.duplicate(project.id, 1)
    first.delete(project.id, 2)
    assert second.list() == ()
    with pytest.raises(ProjectNotFound):
        second.get(project.id)
    assert not list((tmp_path / "payloads").iterdir())


def test_upload_duplicate_and_export_independent_payloads(tmp_path: Path) -> None:
    projects = service(tmp_path)
    original = projects.create(META)
    original = projects.add_file(original.id, 1, "Mods/aircraft/entry.lua", BytesIO(b"one"), 3)
    duplicated = projects.duplicate(original.id, original.revision)
    assert duplicated.id != original.id and duplicated.revision == 1
    assert duplicated.metadata == original.metadata
    assert projects.entries(duplicated.id) == projects.entries(original.id)
    assert duplicated.payload_id != original.payload_id
    changed = projects.add_file(duplicated.id, 1, "Mods/other.txt", BytesIO(b"two"), 3)
    assert changed.revision == 2
    assert "Mods/other.txt" not in {e.path for e in projects.entries(original.id)}
    for project in (original, changed):
        output = tmp_path / project.id.hex
        output.mkdir()
        archive = projects.export(project.id, project.revision, output)
        rebuilt = projects.import_archive(archive, project.metadata.target)
        assert projects.preview(rebuilt.id).entries == projects.preview(project.id).entries
        with ZipFile(archive) as zipped:
            assert zipped.read("Aircraft/Mods/aircraft/entry.lua") == b"one"
            if project.id == changed.id:
                assert zipped.read("Aircraft/Mods/other.txt") == b"two"
            else:
                assert "Aircraft/Mods/other.txt" not in zipped.namelist()
    projects.delete(original.id, original.revision)
    assert service(tmp_path).entries(changed.id) == projects.entries(changed.id)


@pytest.mark.parametrize("path", ["../outside", "/absolute", "C:/drive", "Mods\\bad", "NUL"])
def test_unsafe_upload_is_atomic(tmp_path: Path, path: str) -> None:
    projects = service(tmp_path)
    project = projects.create(META)
    with pytest.raises(PackageError):
        projects.add_file(project.id, 1, path, BytesIO(b"x"), 1)
    assert projects.get(project.id) == project
    assert projects.entries(project.id) == ()
    assert len(list((tmp_path / "payloads").iterdir())) == 1


@pytest.mark.parametrize("path", ["mods/new.txt", "Mods/a.txt", "Mods/a.txt/child"])
def test_collisions_and_overwrites_fail(tmp_path: Path, path: str) -> None:
    projects = service(tmp_path)
    project = projects.create(META)
    project = projects.add_file(project.id, 1, "Mods/a.txt", BytesIO(b"old"), 3)
    with pytest.raises(PackageError):
        projects.add_file(project.id, 2, path, BytesIO(b"new"), 3)
    assert projects.get(project.id) == project
    assert len(list((tmp_path / "payloads").iterdir())) == 1


@pytest.mark.parametrize(("content", "size"), [(b"x", 2), (b"too long", 2), (b"", -1)])
def test_bad_stream_does_not_publish(tmp_path: Path, content: bytes, size: int) -> None:
    projects = service(tmp_path)
    project = projects.create(META)
    with pytest.raises(PackageError):
        projects.add_file(project.id, 1, "bad.txt", BytesIO(content), size)
    assert projects.get(project.id) == project
    assert projects.entries(project.id) == ()
    assert len(list((tmp_path / "payloads").iterdir())) == 1


def test_storage_limits_and_empty_draft(tmp_path: Path) -> None:
    projects = service(tmp_path, ArchiveLimits(max_total_bytes=3, max_file_bytes=3, max_entries=3))
    project = projects.create(META)
    with pytest.raises(PackageError):
        projects.preview(project.id)
    project = projects.add_file(project.id, 1, "a.txt", BytesIO(b"abc"), 3)
    with pytest.raises(PackageError, match="Total expanded"):
        projects.add_file(project.id, 2, "b.txt", BytesIO(b"x"), 1)
    with pytest.raises(PackageError, match="Entry size"):
        projects.add_file(project.id, 2, "b.txt", BytesIO(b"abcd"), 4)
    assert projects.get(project.id) == project


def test_database_failure_preserves_previous_snapshot(tmp_path: Path) -> None:
    projects = service(tmp_path)
    project = projects.create(META)
    with connect(tmp_path / "projects.sqlite3") as db:
        db.execute(
            "CREATE TRIGGER reject_edit BEFORE UPDATE ON projects "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    with pytest.raises(IntegrityError):
        projects.add_file(project.id, 1, "never.txt", BytesIO(b"data"), 4)
    assert service(tmp_path).get(project.id) == project
    assert projects.entries(project.id) == ()
    assert len(list((tmp_path / "payloads").iterdir())) == 1


def test_recovery_removes_only_orphans(tmp_path: Path) -> None:
    projects = service(tmp_path)
    project = projects.create(META)
    storage = tmp_path / "payloads"
    orphan = storage / f"snapshot-{uuid4().hex}"
    orphan.mkdir()
    (orphan / "payload").mkdir()
    other = storage / uuid4().hex
    other.mkdir()
    projects.recover()
    assert not orphan.exists()
    assert other.is_dir()
    assert projects.get(project.id) == project


def test_concurrent_edit_has_exactly_one_winner(tmp_path: Path) -> None:
    projects = service(tmp_path)
    project = projects.create(META)

    def edit(name: str) -> bool:
        try:
            service(tmp_path).add_file(project.id, 1, name, BytesIO(b"x"), 1)
            return True
        except RevisionConflict:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(edit, ("one.txt", "two.txt")))
    assert sorted(outcomes) == [False, True]
    assert projects.get(project.id).revision == 2
    assert len(projects.entries(project.id)) == 1


def test_unsupported_database_schema_is_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "projects.sqlite3"
    with connect(db_path) as db:
        db.execute("PRAGMA user_version = 99")
    with pytest.raises(PackageError, match="schema version"):
        SQLiteProjectRepository(db_path)


def test_import_failure_does_not_leave_project_or_snapshot(tmp_path: Path) -> None:
    projects = service(tmp_path)
    archive = tmp_path / "Aircraft.zip"
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("Aircraft/../outside.txt", "unsafe")
    with pytest.raises(PackageError):
        projects.import_archive(archive, TargetProfile.INSTALLATION)
    assert projects.list() == ()
    assert not list((tmp_path / "payloads").iterdir())


def test_export_refuses_cross_project_output_and_stale_revision(tmp_path: Path) -> None:
    projects = service(tmp_path)
    first = projects.create(META)
    first = projects.add_file(first.id, 1, "a.txt", BytesIO(b"x"), 1)
    second = projects.create(META)
    storage = FileProjectStorage(tmp_path / "payloads")
    with pytest.raises(PackageError, match="outside all project"):
        projects.export(first.id, 2, storage.path(second.payload_id))
    with pytest.raises(RevisionConflict):
        projects.export(first.id, 1, tmp_path)
    assert projects.entries(second.id) == ()


def test_cleanup_failure_does_not_misreport_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    storage = FileProjectStorage(tmp_path / "payloads")
    repository = SQLiteProjectRepository(tmp_path / "projects.sqlite3")
    engine = ZipPackageEngine()
    projects = ProjectService(
        repository, storage, PackageService(engine.preview, engine.export, engine.import_archive)
    )
    project = projects.create(META)

    def fail_cleanup(live_ids: object) -> None:
        raise OSError("simulated disk error")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "recover", fail_cleanup)
        updated = projects.add_file(project.id, 1, "a.txt", BytesIO(b"x"), 1)
        assert "cleanup deferred" in caplog.text
        assert projects.get(project.id) == updated
        assert len(list((tmp_path / "payloads").iterdir())) == 2
    projects.recover()
    assert len(list((tmp_path / "payloads").iterdir())) == 1
    assert projects.entries(project.id)[0].path == "a.txt"


def test_repository_compares_revision_in_sql(tmp_path: Path) -> None:
    repository = SQLiteProjectRepository(tmp_path / "projects.sqlite3")
    projects = service(tmp_path)
    project = projects.create(META)
    with repository.transaction() as records:
        with pytest.raises(RevisionConflict):
            records.update(project, 99)
        with pytest.raises(RevisionConflict):
            records.delete(project.id, 99)
    assert projects.get(project.id) == project


def test_repository_refuses_directory_as_database(tmp_path: Path) -> None:
    db = tmp_path / "projects.sqlite3"
    db.mkdir()
    with pytest.raises(PackageError, match="regular file"):
        SQLiteProjectRepository(db)


def test_storage_rejects_symlinked_ancestor_and_orphan(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "protected.txt").write_bytes(b"unchanged")
    link = tmp_path / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink creation is unavailable")
    with pytest.raises(PackageError, match="reparse|Symbolic"):
        FileProjectStorage(link / "payloads")
    assert not (outside / "payloads").exists()
    projects = service(tmp_path)
    orphan = tmp_path / "payloads" / f"snapshot-{uuid4().hex}"
    orphan.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PackageError, match="reparse|Symbolic"):
        projects.recover()
    assert (outside / "protected.txt").read_bytes() == b"unchanged"
