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
    response = create_app({"PROJECT_DATA_ROOT": tmp_path}).test_client().get("/")
    assert response.status_code == 200
    assert b"OVGME Package Builder" in response.data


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
