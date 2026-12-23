from io import BytesIO
from pathlib import Path
from stat import S_IFLNK
from zipfile import ZipFile, ZipInfo

import pytest
from flask.testing import FlaskClient
from test_merge import archive, preview_key, seeded
from test_web_editor import token

from ovgme_builder import create_app
from ovgme_builder.application.staging import StagedOperation
from ovgme_builder.domain.deployment_progress import DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.upload import UploadFile
from ovgme_builder.infrastructure import project_storage
from ovgme_builder.infrastructure.update_source import copy_update


@pytest.fixture
def client(tmp_path: Path) -> FlaskClient:
    return create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True}).test_client()


def stage(client: FlaskClient, csrf: str, source: BytesIO, key: str = "test") -> str:
    base = "/repair/" + key
    response = client.post(
        base + "/stage",
        data={
            "csrf_token": csrf,
            "archive": (source, "download.zip"),
        },
    )
    assert response.status_code == 303, response.data
    assert response.location == base + "/map"
    return base


def mapping(client: FlaskClient, csrf: str, base: str, source: str, **fields: str) -> None:
    response = client.post(
        base + "/map",
        data={
            "csrf_token": csrf,
            "source": source,
            "name": "Recovered",
            "target": "generic",
            "version": "2.0",
            **fields,
        },
    )
    assert response.status_code == 303, response.data


def publish(client: FlaskClient, csrf: str, base: str) -> str:
    response = client.post(
        base + "/apply",
        data={
            "csrf_token": csrf,
            "preview_key": preview_key(client, base),
            "confirm": "yes",
        },
    )
    assert response.status_code == 303, response.data
    assert response.location
    return response.location


def test_nested_repair_new_project_preserves_existing(client: FlaskClient) -> None:
    existing, csrf = seeded(client)
    assert b"Inspect / repair ZIP" in client.get("/").data
    assert b"Inspect archive" in client.get("/repair").data
    original = archive(
        {
            "Wrapper/Mods/aircraft/a.lua": b"good",
            "Wrapper/Empty/": b"",
            "notes.txt": b"outside",
            "Other/file": b"ignored",
            "VERSION.txt": b"\xff invalid",
        }
    )
    data = original.getvalue()
    base = stage(client, csrf, original)
    diagnostic = client.get(base + "/map")
    assert b"ZIP integrity and safety checks passed" in diagnostic.data
    assert b"Not import-compatible" in diagnostic.data
    assert b"Wrapper/Mods" in diagnostic.data
    mapping(client, csrf, base, "Wrapper", author="Example", description="Recovered content")
    review = client.get(base)
    assert b"Recovered/Mods/aircraft/a.lua" in review.data
    assert b"notes.txt" in review.data
    assert b"Other/file" in review.data
    project = publish(client, csrf, base)
    assert project != existing
    assert b"Revision 2" in client.get(existing).data
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "1"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Recovered/Mods/aircraft/a.lua") == b"good"
        assert zipped.read("VERSION.txt") == b"2.0"
        assert zipped.read("README.txt") == b"Author: Example\n\nRecovered content"
        assert "Recovered/Empty/" in zipped.namelist()
        assert not any("Other" in n or "notes.txt" in n for n in zipped.namelist())
    with ZipFile(BytesIO(data)) as zipped:
        assert zipped.read("Other/file") == b"ignored"


def test_rootless_and_explicit_document_exclusion(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"file.dll": b"a", "VERSION.txt": b"old"}))
    mapping(client, csrf, base, "/", exclude="VERSION.txt")
    project = publish(client, csrf, base)
    result = client.post(
        project + "/export", data={"csrf_token": csrf, "revision": "1"}, buffered=True
    )
    with ZipFile(BytesIO(result.data)) as zipped:
        assert zipped.read("Recovered/file.dll") == b"a"
        assert "Recovered/VERSION.txt" not in zipped.namelist()


def test_import_compatible_metadata_is_suggested(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(
        client,
        csrf,
        archive({"Mod/file": b"a", "VERSION.txt": b"1.2", "README.txt": b"Original description"}),
    )
    result = client.get(base + "/map")
    assert b"archive is import-compatible" in result.data
    assert b'option value="Mod" selected' in result.data
    assert b"Original description" in result.data
    assert b"1.2" in result.data


def test_bad_metadata_can_be_corrected(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"Mod/file": b"a", "VERSION.txt": b"\xff"}))
    assert b"Unsupported metadata encoding" in client.get(base + "/map").data
    mapping(client, csrf, base, "Mod")
    publish(client, csrf, base)


@pytest.mark.parametrize(
    "entries",
    [
        {"../escape": b"x"},
        {"One/A": b"x", "One/a": b"y"},
        {"x": b"a", "x/y": b"b"},
    ],
)
def test_unsafe_paths_are_not_repairable(client: FlaskClient, entries: dict[str, bytes]) -> None:
    csrf = token(client)
    result = client.post(
        "/repair/bad/stage",
        data={
            "csrf_token": csrf,
            "archive": (archive(entries), "bad.zip"),
        },
    )
    assert result.status_code == 400
    assert client.get("/repair/bad/map").status_code == 409


def test_symlink_and_corruption_never_repairable(client: FlaskClient) -> None:
    csrf = token(client)
    payload = BytesIO()
    with ZipFile(payload, "w") as zipped:
        link = ZipInfo("link")
        link.create_system = 3
        link.external_attr = (S_IFLNK | 0o777) << 16
        zipped.writestr(link, "target")
    payload.seek(0)
    damaged = archive({"Mod/file": b"crc_payload_unique"}).getvalue()
    corrupt = BytesIO(damaged.replace(b"crc_payload_unique", b"crc_payload_broken"))
    for source in (payload, corrupt, BytesIO(b"not a zip")):
        result = client.post(
            "/repair/bad/stage",
            data={
                "csrf_token": csrf,
                "archive": (source, "bad.zip"),
            },
        )
        assert result.status_code == 400, result.data
        assert client.get("/repair/bad/map").status_code == 409


def test_confirmation_is_bound_to_latest_mapping_and_single_use(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"A/file": b"a", "B/file": b"b"}))
    mapping(client, csrf, base, "A")
    old = preview_key(client, base)
    mapping(client, csrf, base, "B")
    assert (
        client.post(
            base + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": old,
            },
        ).status_code
        == 409
    )
    key = preview_key(client, base)
    assert (
        client.post(
            base + "/apply",
            data={
                "csrf_token": csrf,
                "preview_key": key,
            },
        ).status_code
        == 400
    )
    publish(client, csrf, base)
    assert (
        client.post(
            base + "/apply",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "preview_key": key,
            },
        ).status_code
        == 409
    )


def test_invalid_mapping_and_cancel(client: FlaskClient) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"Mod/file": b"a", "Empty/": b""}))
    for source, exclusion in (("", ""), ("Missing", ""), ("Empty", ""), ("/", "Mod/file")):
        result = client.post(
            base + "/map",
            data={
                "csrf_token": csrf,
                "name": "Recovered",
                "target": "generic",
                "source": source,
                "exclude": exclusion,
            },
        )
        assert result.status_code == 400
    mapping(client, csrf, base, "Mod")
    assert client.post(base + "/cancel", data={"csrf_token": csrf}).status_code == 303
    assert client.get(base).status_code == 409
    assert b"0 saved" in client.get("/").data


def test_final_limits_checked_before_creation(tmp_path: Path) -> None:
    client = create_app(
        {
            "PROJECT_DATA_ROOT": tmp_path / "private",
            "TESTING": True,
            "ARCHIVE_LIMITS": ArchiveLimits(max_total_bytes=10),
        }
    ).test_client()
    csrf = token(client)
    base = stage(client, csrf, archive({"file": b"1234567890"}))
    result = client.post(
        base + "/map",
        data={
            "csrf_token": csrf,
            "source": "/",
            "name": "Recovered",
            "target": "generic",
            "version": "1",
        },
    )
    assert result.status_code == 400
    assert b"Total expanded size exceeds limit" in result.data
    assert b"0 saved" in client.get("/").data


def test_cancel_copy_rolls_back(client: FlaskClient, monkeypatch: pytest.MonkeyPatch) -> None:
    csrf = token(client)
    base = stage(client, csrf, archive({"file": b"data"}))
    mapping(client, csrf, base, "/")

    def cancel_copy(upload: UploadFile, target: Path, progress: DeploymentProgress) -> None:
        copy_update(upload, target, progress)
        assert isinstance(progress, StagedOperation)
        progress.cancel()

    monkeypatch.setattr(project_storage, "copy_update", cancel_copy)
    result = client.post(
        base + "/apply",
        data={
            "csrf_token": csrf,
            "preview_key": preview_key(client, base),
            "confirm": "yes",
        },
    )
    assert result.status_code == 400
    assert b"canceled" in result.data
    assert b"0 saved" in client.get("/").data
    root = Path(client.application.config["PROJECT_DATA_ROOT"]) / "payloads"
    assert not list(root.iterdir())
