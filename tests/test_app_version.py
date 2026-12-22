import sys
from pathlib import Path

import pytest

from ovgme_builder import app_version, create_app


def test_source_version_overrides_stale_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "src" / "ovgme_builder"
    package.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "9.8.7"\n', encoding="utf-8")
    monkeypatch.setattr(app_version, "__file__", str(package / "app_version.py"))
    monkeypatch.setattr(app_version, "version", lambda name: "1.0.0")
    assert app_version.application_version() == "9.8.7"
    client = create_app({"PROJECT_DATA_ROOT": tmp_path / "projects", "TESTING": True}).test_client()
    assert b"Version 9.8.7 " in client.get("/about").data


def test_frozen_version_overrides_stale_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_version, "__file__", str(tmp_path / "app_version.py"))
    monkeypatch.setattr(app_version, "version", lambda name: "1.0.0")
    (tmp_path / "_build_version.txt").write_text("9.8.7\n", encoding="ascii")
    assert app_version.application_version() == "9.8.7"


@pytest.mark.parametrize("layout", ["site-packages", "src"])
def test_installed_version_uses_distribution_metadata(
    layout: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        app_version, "__file__", str(tmp_path / layout / "ovgme_builder" / "app_version.py")
    )
    monkeypatch.setattr(app_version, "version", lambda name: "9.8.7")
    assert app_version.application_version() == "9.8.7"
