from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from ovgme_builder import create_project_service
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import RevisionConflict
from ovgme_builder.domain.upload import UploadFile


def test_batch_folder_operations_and_bytes(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    project = service.create(PackageMetadata("Demo", TargetProfile.SAVED_GAMES))
    project = service.add_files(
        project.id,
        project.revision,
        (UploadFile("Mods/a.txt", BytesIO(b"a"), 1), UploadFile("Mods/b.txt", BytesIO(b"b"), 1)),
        ("Empty",),
    )
    assert project.revision == 2
    assert {entry.path for entry in service.entries(project.id)} == {
        "Mods",
        "Mods/a.txt",
        "Mods/b.txt",
        "Empty",
    }
    project = service.create_folder(project.id, 2, "Mods/Other")
    project = service.rename_entry(project.id, 3, "Mods", "mods")
    project = service.rename_entry(project.id, 4, "mods/a.txt", "x.txt")
    project = service.delete_entry(project.id, 5, "mods/b.txt")
    assert {entry.path for entry in service.entries(project.id)} == {
        "Empty",
        "mods",
        "mods/Other",
        "mods/x.txt",
    }
    output = tmp_path / "output"
    output.mkdir()
    with ZipFile(service.export(project.id, 6, output)) as archive:
        assert archive.read("Demo/mods/x.txt") == b"a"
    project = service.delete_entry(project.id, 6, "mods")
    assert [entry.path for entry in service.entries(project.id)] == ["Empty"]


def test_batch_rollback_conflict_and_bad_stream(tmp_path: Path) -> None:
    service = create_project_service(tmp_path)
    p = service.create(PackageMetadata("Demo", TargetProfile.INSTALLATION))
    p = service.add_file(p.id, 1, "Mods/a.txt", BytesIO(b"old"), 3)
    for uploads in (
        (UploadFile("Mods/new.txt", BytesIO(b"x"), 1), UploadFile("mods/b.txt", BytesIO(b"y"), 1)),
        (UploadFile("Mods/new.txt", BytesIO(b"x"), 1), UploadFile("Mods/b.txt", BytesIO(b""), 1)),
    ):
        with pytest.raises(PackageError):
            service.add_files(p.id, 2, uploads)
        assert service.get(p.id) == p
    with pytest.raises(PackageError):
        service.create_folder(p.id, 2, "Mods")
    with pytest.raises(PackageError):
        service.rename_entry(p.id, 2, "Mods/a.txt", "../escape")
    with pytest.raises(PackageError):
        service.rename_entry(p.id, 2, "Mods/missing", "other")
    with pytest.raises(PackageError):
        service.delete_entry(p.id, 2, "mods/a.txt")
    with pytest.raises(RevisionConflict):
        service.delete_entry(p.id, 1, "Mods")
    assert service.get(p.id) == p
    assert len(list((tmp_path / "payloads").iterdir())) == 1
