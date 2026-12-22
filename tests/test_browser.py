from collections.abc import Iterator
from os import environ
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from ovgme_builder import create_app


@pytest.fixture
def live_url(tmp_path: Path) -> Iterator[str]:
    server = make_server("127.0.0.1", 0, create_app({"PROJECT_DATA_ROOT": tmp_path}))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.browser
def test_browser_startup(live_url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            expect(page.get_by_role("heading", name="OVGME Package Builder")).to_be_visible()
            response = page.request.get(f"{live_url}/health")
            assert response.ok
            assert response.json() == {"status": "ok"}
        finally:
            browser.close()
