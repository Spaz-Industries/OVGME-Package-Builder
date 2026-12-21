from flask.testing import FlaskClient

from ovgme_builder import create_app


def test_health() -> None:
    client: FlaskClient = create_app().test_client()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_home() -> None:
    response = create_app().test_client().get("/")
    assert response.status_code == 200
    assert b"OVGME Package Builder" in response.data


def test_factory_creates_independent_apps() -> None:
    first = create_app()
    second = create_app()
    first.config["TESTING"] = True
    assert not second.testing
