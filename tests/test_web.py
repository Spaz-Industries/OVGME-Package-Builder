from pathlib import Path

from flask.testing import FlaskClient

from ovgme_builder import create_app
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.package import PackageMetadata, TargetProfile


def test_health(tmp_path: Path) -> None:
    client: FlaskClient = create_app({"PROJECT_DATA_ROOT": tmp_path}).test_client()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_home(tmp_path: Path) -> None:
    client = create_app({"PROJECT_DATA_ROOT": tmp_path}).test_client()
    response = client.get("/")
    assert response.status_code == 200
    assert b"BIFROST VECTOR" in response.data
    assert b"Universal Package &amp; Deployment Manager" in response.data
    assert b"brand/bifrost-vector.png" in response.data
    assert b'rel="icon"' in response.data
    logo = client.get("/static/brand/bifrost-vector.png")
    assert logo.status_code == 200
    assert logo.mimetype == "image/png"
    assert logo.data.startswith(b"\x89PNG\r\n\x1a\n")
    about = client.get("/about")
    assert b"BIFROST VECTOR" in about.data and b"Spaz Industries" in about.data
    assert b"OvGME-compatible archives remain supported" in about.data


def test_factory_creates_independent_apps(tmp_path: Path) -> None:
    first = create_app({"PROJECT_DATA_ROOT": tmp_path / "first"})
    second = create_app({"PROJECT_DATA_ROOT": tmp_path / "second"})
    first.config["TESTING"] = True
    assert not second.testing
    projects: ProjectService = first.extensions["ovgme_projects"]
    other: ProjectService = second.extensions["ovgme_projects"]
    project = projects.create(PackageMetadata("Demo", TargetProfile.SAVED_GAMES))
    assert other.list() == ()
    restarted: ProjectService = create_app({"PROJECT_DATA_ROOT": tmp_path / "first"}).extensions[
        "ovgme_projects"
    ]
    assert restarted.get(project.id) == project
