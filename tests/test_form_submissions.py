import re
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from typing import cast
from zipfile import ZipFile

import pytest
from flask.testing import FlaskClient

from ovgme_builder import create_app
from ovgme_builder.application import form_submissions
from ovgme_builder.application.form_submissions import FormSubmissions
from ovgme_builder.application.legacy_archives import LegacyArchives
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.project import RevisionConflict


def test_form_claims_are_one_shot_scoped_and_serialized() -> None:
    forms = FormSubmissions()
    first = forms.issue("owner", "/import")
    other = forms.issue("owner", "/import")
    with (
        pytest.raises(RevisionConflict, match="no longer valid"),
        forms.claim(first, "other", "/import"),
    ):
        pytest.fail("receipt belongs to a different session")
    with (
        pytest.raises(RevisionConflict, match="no longer valid"),
        forms.claim(first, "owner", "/projects"),
    ):
        pytest.fail("receipt belongs to a different action")
    with pytest.raises(RevisionConflict, match="not finished"):
        forms.results(first, "owner", "/import")
    ready, release = Event(), Event()

    def run() -> None:
        with forms.claim(first, "owner", "/import") as receipt:
            ready.set()
            assert release.wait(5)
            receipt.results = (("success", "Imported one."),)

    worker = Thread(target=run)
    worker.start()
    try:
        assert ready.wait(5)
        with (
            pytest.raises(RevisionConflict, match="already submitted"),
            forms.claim(first, "owner", "/import"),
        ):
            pytest.fail("same form ran twice")
        with (
            pytest.raises(RevisionConflict, match="already running"),
            forms.claim(other, "owner", "/import"),
        ):
            pytest.fail("same action ran concurrently")
        with pytest.raises(RevisionConflict, match="not finished"):
            forms.results(first, "owner", "/import")
    finally:
        release.set()
        worker.join(5)
    assert forms.results(first, "owner", "/import") == (("success", "Imported one."),)
    with (
        pytest.raises(RevisionConflict, match="already submitted"),
        forms.claim(first, "owner", "/import"),
    ):
        pytest.fail("completed form ran twice")
    with pytest.raises(RuntimeError, match="interrupted"), forms.claim(other, "owner", "/import"):
        raise RuntimeError("interrupted")
    with (
        pytest.raises(RevisionConflict, match="already submitted"),
        forms.claim(other, "owner", "/import"),
    ):
        pytest.fail("ambiguous failure must not replay")


def test_eviction_never_reissues_stale_or_active_forms(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(form_submissions, "MAX_RECEIPTS", 2)
    forms = FormSubmissions()
    active = forms.issue("owner", "/first")
    stale = forms.issue("owner", "/second")
    with forms.claim(active, "owner", "/first"):
        new = forms.issue("owner", "/second")
        with (
            pytest.raises(RevisionConflict, match="no longer valid"),
            forms.claim(stale, "owner", "/second"),
        ):
            pytest.fail("evicted receipt was accepted")
        with forms.claim(new, "owner", "/second"):
            with pytest.raises(RevisionConflict, match="Too many"):
                forms.issue("owner", "/third")


def form_data(client: FlaskClient, page: str, action: str) -> dict[str, str]:
    response = client.get(page)
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    form = re.search(r'<form[^>]*action="' + re.escape(action) + r'"[^>]*>(.*?)</form>', text, re.S)
    assert form is not None
    data = {}
    for name in ("csrf_token", "submission_id"):
        match = re.search(r'name="' + name + r'" value="([^"]+)"', form.group(1))
        assert match is not None
        data[name] = match.group(1)
    return data


def test_create_import_and_duplicate_reject_replays(tmp_path: Path) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path, "TESTING": True})
    client = app.test_client()
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    new = {**form_data(client, "/", "/projects"), "name": "Demo", "target": "generic"}
    result = client.post("/projects", data=new)
    assert result.status_code == 303 and result.location
    assert client.post("/projects", data=new).status_code == 409
    assert client.post("/projects", data={**new, "submission_id": ""}).status_code == 409
    duplicate = result.location + "/duplicate"
    copied = {**form_data(client, result.location, duplicate), "revision": "1"}
    assert client.post(duplicate, data=copied).status_code == 303
    assert client.post(duplicate, data=copied).status_code == 409
    source = BytesIO()
    with ZipFile(source, "w") as archive:
        archive.writestr("Demo/file.txt", b"fixture")
    data = {**form_data(client, "/", "/import"), "target": "generic"}
    for status in (303, 409):
        response = client.post(
            "/import", data={**data, "archive": (BytesIO(source.getvalue()), "Demo.zip")}
        )
        assert response.status_code == status
    # Explicit duplicate and import remain valid; only accidental replay is refused.
    assert len(projects.list()) == 3


def test_legacy_receipt_get_refresh_does_not_reimport(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    with ZipFile(library / "Demo.zip", "w") as archive:
        archive.writestr("Demo/file.txt", b"fixture")
    app = create_app({"PROJECT_DATA_ROOT": tmp_path / "private", "TESTING": True})
    cast(LegacyArchives, app.extensions["ovgme_legacy"]).configure(str(library))
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    client = app.test_client()
    data = {
        **form_data(client, "/legacy", "/legacy/import"),
        "archives": "Demo.zip",
        "library_root": str(library.resolve()),
        "target": "generic",
    }
    response = client.post("/legacy/import", data=data)
    assert response.status_code == 303 and response.location
    assert response.location.startswith("/legacy?receipt=")
    for _ in range(3):
        result = client.get(response.location)
        assert b"Imported Demo." in result.data
        assert len(projects.list()) == 1
    assert client.post("/legacy/import", data=data).status_code == 409
    assert len(projects.list()) == 1
    assert app.test_client().get(response.location).status_code == 409
    # A new, user-initiated import is not blocked solely because the name matches.
    data.update(form_data(client, "/legacy", "/legacy/import"))
    assert client.post("/legacy/import", data=data).status_code == 303
    assert len(projects.list()) == 2
