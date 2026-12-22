from pathlib import Path
from typing import cast

import pytest
from flask.testing import FlaskClient

from ovgme_builder import create_app
from ovgme_builder.application.legacy_archives import LegacyArchives
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.directory_browser import browse_folder


@pytest.fixture
def browser(tmp_path: Path) -> tuple[Path, LegacyArchives, FlaskClient]:
    root = tmp_path / "library-parent"
    root.mkdir()
    app = create_app({"PROJECT_DATA_ROOT": root / "private", "TESTING": True})
    return root, cast(LegacyArchives, app.extensions["ovgme_legacy"]), app.test_client()


def test_folder_navigation_and_selection(browser: tuple[Path, LegacyArchives, FlaskClient]) -> None:
    root, library, _ = browser
    child = root / "My OvGME Packages"
    child.mkdir()
    (root / "not-a-folder.zip").write_bytes(b"not exposed")
    (root / "A folder").mkdir()
    listing = library.browse(str(root))
    assert listing.path == str(root.resolve())
    assert listing.parent == str(root.resolve().parent)
    assert not listing.selectable  # ancestor of private workspace
    assert [entry.name for entry in listing.folders] == ["A folder", "My OvGME Packages"]
    selected = library.browse(str(child))
    assert selected.selectable
    assert selected.folders == ()
    assert library.configured() == ""
    library.configure(selected.path)
    assert library.configured() == str(child.resolve())


def test_roots_and_unsafe_paths(browser: tuple[Path, LegacyArchives, FlaskClient]) -> None:
    root, library, _ = browser
    drives = library.browse("")
    assert not drives.selectable
    assert drives.path == ""
    assert drives.folders
    volume = library.browse(str(Path(root.anchor)))
    assert not volume.selectable
    assert volume.parent == ""
    with pytest.raises(PackageError):
        library.browse(str(root / "private"))
    for path in ("relative/path", str(root / "missing"), str(root / "..")):
        with pytest.raises(PackageError):
            library.browse(path)


def test_browser_does_not_follow_links(tmp_path: Path) -> None:
    root = tmp_path / "browse"
    root.mkdir()
    other = tmp_path / "elsewhere"
    other.mkdir()
    alias = root / "link"
    try:
        alias.symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("Symbolic links unavailable")
    assert browse_folder(str(root), ()).folders == ()
    with pytest.raises(PackageError):
        browse_folder(str(alias), ())


def test_http_browsing_requires_local_csrf(
    browser: tuple[Path, LegacyArchives, FlaskClient],
) -> None:
    root, library, client = browser
    (root / "packages").mkdir()
    page = client.get("/legacy")
    assert b"Browse" in page.data
    with client.session_transaction() as session:
        csrf = session["csrf_token"]
    headers = {"Accept": "application/json", "X-CSRF-Token": csrf}
    assert client.post("/legacy/browse", data={"path": str(root)}).status_code == 403
    response = client.post("/legacy/browse", data={"path": str(root)}, headers=headers)
    assert response.status_code == 200
    data = response.get_json()
    assert data["folders"] == [{"name": "packages", "path": str(root / "packages")}]
    assert not data["selectable"]
    assert (
        client.post(
            "/legacy/browse",
            data={"path": str(root / "private")},
            headers=headers,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/legacy/browse",
            data={"path": str(root)},
            headers=headers,
            environ_overrides={"REMOTE_ADDR": "192.0.2.1"},
        ).status_code
        == 403
    )
    assert library.configured() == ""
