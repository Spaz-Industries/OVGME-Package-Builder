from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from sqlite3 import IntegrityError, OperationalError, connect
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest

from ovgme_builder.application.packages import PackageService
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails, ProjectNotFound, RevisionConflict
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


def create_v1_fixture(tmp_path: Path, target: TargetProfile) -> tuple[UUID, UUID, str]:
    project_id, payload_id = uuid4(), uuid4()
    stamp = "2026-12-01T12:34:56+00:00"
    path = tmp_path / "projects.sqlite3"
    # Historical v1 schema: retain an independent fixture, not the current creation DDL.
    with connect(path) as db:
        db.execute("""
            CREATE TABLE projects (
                id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL,
                target TEXT NOT NULL CHECK(target IN ('saved_games', 'installation')),
                version TEXT, description TEXT, author TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 1),
                payload_id TEXT NOT NULL UNIQUE
            )
        """)
        db.execute("PRAGMA user_version = 1")
        db.execute(
            "INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project_id.hex,
                "Legacy Mod",
                target.value,
                "1.0.0.0",
                "Description",
                "Author",
                stamp,
                stamp,
                7,
                payload_id.hex,
            ),
        )
    storage = FileProjectStorage(tmp_path / "payloads")
    storage.create(payload_id)
    (storage.path(payload_id) / "original.txt").write_bytes(b"legacy")
    return project_id, payload_id, stamp


@pytest.mark.parametrize("target", [TargetProfile.SAVED_GAMES, TargetProfile.INSTALLATION])
def test_migrate_v1_preserves_existing_project_and_payload(
    tmp_path: Path, target: TargetProfile
) -> None:
    project_id, payload_id, stamp = create_v1_fixture(tmp_path, target)
    path = tmp_path / "projects.sqlite3"
    storage = FileProjectStorage(tmp_path / "payloads")
    projects = service(tmp_path)
    projects.recover()
    existing = projects.get(project_id)
    assert existing.metadata == PackageMetadata(
        "Legacy Mod", target, "1.0.0.0", "Description", "Author"
    )
    assert existing.payload_id == payload_id and existing.revision == 7
    assert existing.created_at.isoformat() == stamp and existing.updated_at.isoformat() == stamp
    assert existing.destination == DestinationDetails()
    assert existing.destination_label == target.label
    assert (storage.path(payload_id) / "original.txt").read_bytes() == b"legacy"
    assert service(tmp_path).get(project_id) == existing
    with connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
    generic = projects.create(PackageMetadata("Generic Mod", TargetProfile.GENERIC))
    assert generic.metadata.target == TargetProfile.GENERIC


def test_v1_failed_migration_rolls_back_table_and_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ovgme_builder.infrastructure import sqlite_projects

    project_id, payload_id, _ = create_v1_fixture(tmp_path, TargetProfile.SAVED_GAMES)
    path = tmp_path / "projects.sqlite3"
    with connect(path) as db:
        original = db.execute("SELECT * FROM projects").fetchall()
    with monkeypatch.context() as patch:
        patch.setattr(sqlite_projects, "_CREATE_PROJECTS", "INVALID SQL")
        with pytest.raises(OperationalError):
            SQLiteProjectRepository(path)
    with connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("SELECT * FROM projects").fetchall() == original
        assert (
            db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'projects_v1'").fetchone()[
                0
            ]
            == 0
        )
    projects = service(tmp_path)
    assert projects.get(project_id).payload_id == payload_id
    storage = FileProjectStorage(tmp_path / "payloads")
    assert (storage.path(payload_id) / "original.txt").read_bytes() == b"legacy"


@pytest.mark.parametrize("target", [TargetProfile.GENERIC, TargetProfile.MSFS_COMMUNITY])
def test_generic_destination_is_project_only_and_persists(
    tmp_path: Path, target: TargetProfile
) -> None:
    projects = service(tmp_path)
    # An existing external directory is deliberately used as the reference. No operation
    # may access it, install into it, or leak its path into the archive.
    outside = tmp_path / "external-app"
    outside.mkdir()
    (outside / "original.txt").write_bytes(b"untouched")
    destination = DestinationDetails("Example Editor", str(outside))
    metadata = PackageMetadata("Editor Colors", target, "1.0.0.0")
    project = projects.create(metadata, destination=destination)
    project = projects.add_file(project.id, 1, "settings/themes/blue.ini", BytesIO(b"blue"), 4)
    assert service(tmp_path).get(project.id).destination == destination
    assert project.destination_label == "Example Editor"
    duplicate = projects.duplicate(project.id, project.revision)
    assert duplicate.destination == destination
    changed = projects.update(project.id, project.revision, metadata)
    assert changed.destination == destination
    output = tmp_path / "archives"
    output.mkdir()
    archive = projects.export(changed.id, changed.revision, output)
    with ZipFile(archive) as zipped:
        assert zipped.read("Editor Colors/settings/themes/blue.ini") == b"blue"
        assert zipped.read("VERSION.txt") == b"1.0.0.0"
        assert not any(
            "external-app" in name or "Example Editor" in name for name in zipped.namelist()
        )
        assert all(str(outside).encode() not in zipped.read(name) for name in zipped.namelist())
    imported = projects.import_archive(archive, TargetProfile.GENERIC, destination=destination)
    assert imported.destination == destination
    assert imported.metadata.target == TargetProfile.GENERIC
    assert imported.metadata.version == metadata.version
    cleared = projects.update(
        imported.id, imported.revision, imported.metadata, destination=DestinationDetails()
    )
    assert cleared.destination == DestinationDetails()
    assert cleared.destination_label == TargetProfile.GENERIC.label
    assert (outside / "original.txt").read_bytes() == b"untouched"
    assert [p.name for p in outside.iterdir()] == ["original.txt"]


@pytest.mark.parametrize(
    ("name", "root"),
    [("a" * 121, None), ("bad\nlabel", None), (None, "a" * 1025), (None, "bad\x00root")],
)
def test_invalid_destination_details(name: str | None, root: str | None) -> None:
    with pytest.raises(PackageError, match="Destination"):
        DestinationDetails(name, root)
