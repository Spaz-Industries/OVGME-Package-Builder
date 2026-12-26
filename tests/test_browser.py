from collections.abc import Iterator
from importlib.metadata import version as package_version
from os import environ
from pathlib import Path
from threading import Event, Thread

import pytest
from playwright.sync_api import Page, expect, sync_playwright
from werkzeug.serving import make_server

from ovgme_builder import create_app
from ovgme_builder.domain.deployment_progress import NO_PROGRESS, DeploymentProgress
from ovgme_builder.infrastructure import deployment_files


@pytest.fixture
def live_url(tmp_path: Path) -> Iterator[str]:
    server = make_server("127.0.0.1", 0, create_app({"PROJECT_DATA_ROOT": tmp_path / "private"}))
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
            expect(page.get_by_role("heading", name="BIFROST VECTOR")).to_be_visible()
            expect(page).to_have_title("BIFROST VECTOR")
            logo = page.locator("img.brand-mark")
            expect(logo).to_be_visible()
            assert logo.evaluate("(img) => img.complete && img.naturalWidth > 0")
            response = page.request.get(f"{live_url}/health")
            assert response.ok
            assert response.json() == {"status": "ok"}
        finally:
            browser.close()


def assert_editor_actions_aligned(page: Page) -> None:
    actions = page.locator(".editor-actions button")
    expect(actions).to_have_count(3)
    boxes = actions.evaluate_all(
        "(buttons) => buttons.map(button => { "
        "const {top, height} = button.getBoundingClientRect(); return {top, height}; })"
    )
    assert all(abs(box["top"] - boxes[0]["top"]) < 1 for box in boxes), boxes
    assert all(abs(box["height"] - boxes[0]["height"]) < 1 for box in boxes), boxes


@pytest.mark.browser
def test_dashboard_editor_package_workflow(live_url: str, tmp_path: Path) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(live_url)
            page.get_by_role("button", name="+ New project").click()
            dialog = page.get_by_role("dialog", name="Create project")
            dialog.get_by_label("Package name").fill("Editor Demo")
            dialog.get_by_label("Version").fill("1.0.0.0")
            dialog.get_by_label("Author").fill("Test Author")
            expect(dialog.get_by_label("Destination profile")).to_have_value("generic")
            dialog.get_by_label("Destination name (optional)").fill("Example Application")
            dialog.get_by_label("Base directory (optional)").fill(r"C:\Apps\Example")
            dialog.get_by_role("button", name="Create project").click()
            expect(page.get_by_role("heading", name="Editor Demo", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Download ZIP")).to_be_disabled()
            assert_editor_actions_aligned(page)
            expect(page.get_by_label("Destination name (optional)")).to_have_value(
                "Example Application"
            )
            expect(page.get_by_label("Base directory (optional)")).to_have_value(r"C:\Apps\Example")

            # Verify browser preflight prevents a known-oversized selection before transfer.
            page.locator("#editor-layout").evaluate(
                "(node) => { node.dataset.maxTotalBytes = '4'; }"
            )
            page.locator("#file-picker").set_input_files(
                {"name": "oversized.txt", "mimeType": "text/plain", "buffer": b"fixture"}
            )
            expect(page.locator("#workspace-error")).to_contain_text("maximum payload size")
            expect(page.get_by_text("Revision 1", exact=True)).to_be_visible()
            page.reload()

            page.get_by_role("button", name="New folder", exact=True).click()
            modal = page.get_by_role("dialog", name="Create folder")
            modal.get_by_label("Folder name").fill("Mods")
            modal.get_by_role("button", name="Create folder").click()
            workspace = page.locator(".workspace-table")
            workspace.get_by_role("button", name="Mods", exact=True).click()

            page.locator("#file-picker").set_input_files(
                {"name": "entry.txt", "mimeType": "text/plain", "buffer": b"fixture"}
            )
            expect(workspace.get_by_text("entry.txt", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Download ZIP")).to_be_enabled()
            assert_editor_actions_aligned(page)

            # Visible feedback under Duplicate must not move the other buttons.
            feedback = page.locator(".editor-actions [data-transfer-error]")
            feedback.evaluate("(node) => node.textContent = 'Try again.'")
            expect(feedback).to_be_visible()
            assert_editor_actions_aligned(page)
            feedback.evaluate("(node) => node.textContent = ''")
            expect(feedback).not_to_be_visible()
            assert_editor_actions_aligned(page)

            folder = tmp_path / "Textures"
            folder.mkdir()
            (folder / "sample.txt").write_bytes(b"texture")
            page.locator("#folder-picker").set_input_files(str(folder))
            expect(workspace.get_by_role("button", name="Textures", exact=True)).to_be_visible()

            transfer = page.evaluate_handle(
                """() => {
                    const data = new DataTransfer();
                    data.items.add(new File(["dragged"], "dropped.txt", {type:"text/plain"}));
                    return data;
                }"""
            )
            page.locator("#drop-zone").dispatch_event("drop", {"dataTransfer": transfer})
            expect(workspace.get_by_text("dropped.txt", exact=True)).to_be_visible()

            workspace.get_by_role("button", name="Rename entry.txt").click()
            modal = page.get_by_role("dialog", name="Rename item")
            modal.get_by_label("New name").fill("renamed.txt")
            modal.get_by_role("button", name="Rename", exact=True).click()
            expect(workspace.get_by_text("renamed.txt", exact=True)).to_be_visible()
            workspace.get_by_role("button", name="Delete dropped.txt").click()
            modal = page.get_by_role("dialog", name="Delete item")
            modal.get_by_label("Confirm deletion").check()
            modal.get_by_role("button", name="Delete item").click()
            expect(workspace.get_by_text("dropped.txt", exact=True)).to_have_count(0)

            page.get_by_label("Package name").fill("Final Demo")
            page.get_by_label("Version").fill("1.0.0.1")
            page.get_by_label("Destination profile").select_option("installation")
            page.get_by_label("Destination name (optional)").fill("")
            page.get_by_label("Base directory (optional)").fill("")
            page.get_by_role("button", name="Save properties").click()
            expect(page.get_by_role("heading", name="Final Demo", exact=True)).to_be_visible()
            expect(page.locator(".editor-meta")).to_contain_text("DCS installation directory")
            expect(page.get_by_text("Final Demo/Mods/renamed.txt", exact=True)).to_be_visible()
            page.get_by_role("button", name="Light theme").click()
            expect(page.locator("html")).to_have_attribute("data-bs-theme", "light")
            separator = page.get_by_role("separator", name="Resize folder panel")
            separator.focus()
            separator.press("ArrowRight")
            expect(separator).to_have_attribute("aria-valuenow", "252")

            with page.expect_download() as result:
                page.get_by_role("button", name="Download ZIP").click()
            download = result.value
            archive = tmp_path / download.suggested_filename
            download.save_as(archive)
            from zipfile import ZipFile

            with ZipFile(archive) as zipped:
                assert zipped.read("VERSION.txt") == b"1.0.0.1"
                assert zipped.read("Final Demo/Mods/renamed.txt") == b"fixture"
                assert zipped.read("Final Demo/Mods/Textures/sample.txt") == b"texture"
                assert "Final Demo/Mods/dropped.txt" not in zipped.namelist()

            original_url = page.url
            page.get_by_role("button", name="Duplicate", exact=True).click()
            expect(page.get_by_text("Independent project copy created.")).to_be_visible()
            assert page.url != original_url
            page.get_by_role("button", name="Delete", exact=True).click()
            modal = page.get_by_role("dialog", name="Delete project")
            modal.get_by_label("Confirm deletion").check()
            modal.get_by_role("button", name="Delete project").click()
            expect(page.get_by_role("heading", name="BIFROST VECTOR")).to_be_visible()
            page.get_by_role("button", name="Import ZIP").click()
            modal = page.get_by_role("dialog", name="Import OvGME package")
            modal.get_by_label("OvGME ZIP file").set_input_files(str(archive))
            expect(modal.get_by_label("Destination profile")).to_have_value("generic")
            modal.get_by_label("Destination profile").select_option("msfs_community")
            modal.get_by_label("Destination name (optional)").fill("Custom Simulator")
            modal.get_by_label("Base directory (optional)").fill("/sim/community")
            modal.get_by_role("button", name="Import package").click()
            expect(page.get_by_text("Package imported as a new project.")).to_be_visible()
            expect(page.get_by_label("Version")).to_have_value("1.0.0.1")
            expect(page.locator(".editor-meta")).to_contain_text("Custom Simulator")
            expect(page.get_by_label("Destination profile")).to_have_value("msfs_community")
            expect(page.get_by_label("Base directory (optional)")).to_have_value("/sim/community")
            expect(page.get_by_text("Final Demo/Mods/renamed.txt", exact=True)).to_be_visible()
            page.set_viewport_size({"width": 390, "height": 844})
            expect(page.get_by_role("heading", name="Package properties")).to_be_visible()
            assert_editor_actions_aligned(page)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            history = page.get_by_role("link", name="Revision history")
            expect(history).to_be_visible()
            history.click()
            expect(page.get_by_role("heading", name="Revision history")).to_be_visible()
        finally:
            browser.close()


@pytest.mark.browser
def test_legacy_library_menu_and_local_deployment(
    live_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from zipfile import ZipFile

    library = tmp_path / "legacy"
    library.mkdir()
    destination = tmp_path / "destination"
    destination.mkdir()
    original = destination / "config.txt"
    original.write_bytes(b"original")
    paused, proceed = Event(), Event()
    removal_paused, removal_proceed = Event(), Event()
    replace = deployment_files._replace

    def pause_copy(
        source: Path,
        root: Path,
        relative: str,
        expected: str | None,
        progress: DeploymentProgress = NO_PROGRESS,
        expected_size: int | None = None,
    ) -> None:
        replace(source, root, relative, expected, progress, expected_size)
        if progress is not NO_PROGRESS and relative == "config.txt":
            if source.parent.name == "new" and not paused.is_set():
                paused.set()
                assert proceed.wait(15)
            elif source.parent.name == "original" and not removal_paused.is_set():
                removal_paused.set()
                assert removal_proceed.wait(15)

    monkeypatch.setattr(deployment_files, "_replace", pause_copy)
    with ZipFile(library / "Sample-download.zip", "w") as archive:
        archive.writestr("Sample/config.txt", b"mod")
        archive.writestr("Sample/new.txt", b"new")
        archive.writestr("VERSION.txt", b"v1.0 Hotfix")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(live_url)
            page.get_by_text("Help", exact=True).click()
            page.get_by_role("link", name="About").click()
            expect(page.get_by_role("heading", name="About BIFROST VECTOR")).to_be_visible()
            expect(
                page.get_by_text(f"Version {package_version('ovgme-package-builder')}", exact=False)
            ).to_be_visible()
            page.get_by_text("File", exact=True).click()
            page.get_by_role("link", name="Legacy package library").click()
            page.get_by_label("Archive directory", exact=True).fill(str(tmp_path))
            page.get_by_role("button", name="Browse…").click()
            picker = page.get_by_role("dialog", name="Choose archive directory")
            expect(picker.get_by_role("button", name="legacy", exact=True)).to_be_visible()
            expect(picker.get_by_role("button", name="private", exact=True)).to_have_count(0)
            expect(picker.get_by_role("button", name="Select folder")).to_be_disabled()
            picker.get_by_role("button", name="legacy", exact=True).click()
            expect(picker.get_by_role("button", name="Select folder")).to_be_enabled()
            picker.get_by_role("button", name="Select folder").click()
            expect(page.get_by_label("Archive directory", exact=True)).to_have_value(
                str(library.resolve())
            )
            expect(page.get_by_label("Sample-download.zip")).to_have_count(0)
            page.get_by_role("button", name="Save directory").click()
            expect(page.get_by_label("Sample-download.zip")).to_be_visible()
            page.get_by_role("button", name="Browse…").click()
            expect(picker.locator("#folder-current")).to_have_text(str(library.resolve()))
            picker.get_by_role("button", name="Up").click()
            expect(picker.get_by_role("button", name="legacy", exact=True)).to_be_visible()
            picker.get_by_role("button", name="Cancel").click()
            expect(page.get_by_label("Archive directory", exact=True)).to_have_value(
                str(library.resolve())
            )
            page.get_by_label("Sample-download.zip").check()
            page.get_by_label("Base directory (optional)").fill(str(destination))
            page.get_by_role("button", name="Import selected packages").click()
            expect(page.get_by_text("Imported Sample.", exact=False)).to_be_visible()
            expect(page.get_by_text("Used internal mod folder", exact=False)).to_be_visible()
            page.get_by_role("link", name="View projects").click()
            card = page.locator(".project-card").filter(has_text="Sample")
            expect(card.get_by_text("Not deployed")).to_be_visible()
            expect(card.get_by_text("v1.0 Hotfix", exact=True)).to_be_visible()
            card.get_by_role("button", name="Deploy").click()
            dialog = page.get_by_role("dialog", name="Deploy mod")
            expect(dialog.get_by_text(str(destination))).to_be_visible()
            expect(dialog.get_by_text("Review complete")).to_be_visible()
            expect(dialog.get_by_role("row").filter(has_text="config.txt")).to_contain_text(
                "Replace"
            )
            expect(dialog.get_by_role("row").filter(has_text="new.txt")).to_contain_text("Add")
            dialog.get_by_label("Search paths").fill("new.txt")
            expect(dialog.get_by_role("row").filter(has_text="config.txt")).to_have_count(0)
            dialog.get_by_label("Search paths").fill("")
            dialog.get_by_role("button", name="Deploy").click()
            progress_dialog = page.get_by_role("dialog", name="Deployment progress")
            expect(progress_dialog).to_be_visible()
            expect(card.locator("[data-mod-trigger]")).to_be_disabled()
            expect(card.locator("[data-mod-trigger]")).to_have_class("btn btn-sm btn-secondary")
            expect(progress_dialog.get_by_text("Copying files to destination")).to_be_visible()
            expect(progress_dialog.get_by_text("3 B / 6 B (50%)")).to_be_visible()
            expect(progress_dialog.get_by_text("config.txt")).to_be_visible()
            assert original.read_bytes() == b"mod"
            # Reconnecting to Projects must resume the same operation.
            page.reload()
            expect(progress_dialog).to_be_visible()
            expect(progress_dialog.get_by_text("3 B / 6 B (50%)")).to_be_visible()
            progress_dialog.get_by_role("button", name="Cancel").click()
            expect(
                progress_dialog.get_by_text("Cancellation requested", exact=False)
            ).to_be_visible()
            proceed.set()
            expect(progress_dialog.get_by_text("Deployment cancelled", exact=True)).to_be_visible()
            expect(
                progress_dialog.get_by_text("Original files restored", exact=False)
            ).to_be_visible()
            progress_dialog.get_by_role("link", name="Back to projects").click()
            expect(card.get_by_text("Not deployed")).to_be_visible()
            assert original.read_bytes() == b"original"
            assert not (destination / "new.txt").exists()
            card.get_by_role("button", name="Deploy").click()
            dialog.get_by_role("button", name="Deploy").click()
            expect(card.get_by_text("Deployed", exact=True)).to_be_visible()
            assert original.read_bytes() == b"mod"
            assert (destination / "new.txt").read_bytes() == b"new"
            card.get_by_role("button", name="Compare").click()
            comparison = page.get_by_role("dialog", name="Compare installed package")
            expect(comparison.get_by_text("Review complete")).to_be_visible()
            expect(comparison.get_by_role("row").filter(has_text="config.txt")).to_contain_text(
                "Matches journal"
            )
            comparison.get_by_role("button", name="Close", exact=True).last.click()
            card.get_by_role("button", name="Remove").click()
            remove_dialog = page.get_by_role("dialog", name="Remove mod")
            remove_dialog.get_by_role("button", name="Remove").click()
            removal = page.get_by_role("dialog", name="Removal progress")
            expect(removal).to_be_visible()
            expect(card.locator("[data-mod-trigger]")).to_be_disabled()
            expect(card.locator("[data-mod-trigger]")).to_have_class("btn btn-sm btn-secondary")
            expect(card.locator("[data-mod-trigger]")).to_have_text("Removing…")
            expect(removal.get_by_text("Restoring original files")).to_be_visible()
            expect(removal.get_by_text("8 B / 8 B (100%)")).to_be_visible()
            assert original.read_bytes() == b"original"
            page.reload()
            expect(removal.get_by_text("8 B / 8 B (100%)")).to_be_visible()
            removal.get_by_role("button", name="Cancel").click()
            expect(removal.get_by_text("Cancellation requested", exact=False)).to_be_visible()
            removal_proceed.set()
            expect(removal.get_by_text("Removal cancelled", exact=True)).to_be_visible()
            expect(removal.get_by_text("Previous file state restored", exact=False)).to_be_visible()
            removal.get_by_role("link", name="Back to projects").click()
            expect(card.get_by_text("Deployed", exact=True)).to_be_visible()
            assert original.read_bytes() == b"mod"
            assert (destination / "new.txt").read_bytes() == b"new"
            card.get_by_role("button", name="Remove").click()
            remove_dialog.get_by_role("button", name="Remove").click()
            expect(card.get_by_text("Not deployed")).to_be_visible()
            assert original.read_bytes() == b"original"
            assert not (destination / "new.txt").exists()
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        finally:
            proceed.set()
            removal_proceed.set()
            browser.close()


@pytest.mark.browser
def test_desktop_legacy_import_locks_and_dismisses_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import cast
    from zipfile import ZipFile

    from ovgme_builder.application.legacy_archives import LegacyArchives
    from ovgme_builder.application.projects import ProjectService
    from ovgme_builder.desktop_server import LocalServer
    from ovgme_builder.domain.package import TargetProfile
    from ovgme_builder.domain.project import DestinationDetails, Project

    library = tmp_path / "library"
    library.mkdir()
    with ZipFile(library / "Large.zip", "w") as archive:
        archive.writestr("Large/file.txt", b"fixture")
    app = create_app({"PROJECT_DATA_ROOT": tmp_path / "private"})
    legacy = cast(LegacyArchives, app.extensions["ovgme_legacy"])
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    legacy.configure(str(library))
    original = legacy.import_one
    paused, proceed = Event(), Event()

    def slow_import(
        name: str,
        target: TargetProfile,
        destination: DestinationDetails,
        *,
        expected_directory: str | None = None,
    ) -> Project:
        paused.set()
        assert proceed.wait(15)
        return original(name, target, destination, expected_directory=expected_directory)

    monkeypatch.setattr(legacy, "import_one", slow_import)
    with LocalServer(app) as server, sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(server.url + "legacy")
            form = page.locator("[data-legacy-import]")
            submit = form.locator('button[type="submit"]')
            submit.click()
            expect(form.get_by_role("alert")).to_contain_text("Select at least one archive")
            expect(submit).to_be_enabled()
            page.get_by_label("Large.zip").check()
            data = form.evaluate("(form) => Object.fromEntries(new FormData(form))")
            submit.click()
            assert paused.wait(5)
            expect(submit).to_be_disabled()
            expect(submit).to_have_text("Importing selected packages…")
            dialog = page.get_by_role("dialog", name="Importing selected packages")
            expect(dialog).to_be_visible()
            page.keyboard.press("Escape")
            expect(dialog).to_be_visible()
            assert not server.lifecycle.request_close()
            # Simulate a repeated submit event and a stale duplicate HTTP request.
            form.dispatch_event("submit")
            duplicate = page.request.post(
                server.url + "legacy/import", form=data, headers={"Accept": "application/json"}
            )
            assert duplicate.status == 409
            assert "already submitted" in duplicate.json()["error"]
            # Simulate a result navigation that does not replace the document.
            # HTTP 204 leaves the current page in place, like a stalled native view.
            page.route("**/legacy?receipt=*", lambda route: route.fulfill(status=204), times=1)
            with page.expect_request(lambda request: "/legacy?receipt=" in request.url):
                proceed.set()
            expect(page.locator("#operation-notice")).to_contain_text("Operation completed.")
            expect(page.locator("#legacy-import-progress")).not_to_be_visible()
            expect(submit).to_be_disabled()
            expect(submit).to_have_text("Completed")
            expect(form).to_have_attribute("aria-busy", "false")
            page.locator("#operation-notice").get_by_role("link", name="View results").click()
            expect(page.get_by_text("Imported Large.", exact=True)).to_be_visible()
            assert "/legacy?receipt=" in page.url
            assert len(projects.list()) == 1
            page.reload()
            expect(page.get_by_text("Imported Large.", exact=True)).to_be_visible()
            assert len(projects.list()) == 1
            page.get_by_label("Large.zip").check()
            page.route(
                "**/legacy/import",
                lambda route: route.fulfill(status=500, json={"error": "Simulated failure."}),
                times=1,
            )
            submit.click()
            expect(form.get_by_role("alert")).to_contain_text("Simulated failure.")
            expect(page.locator("#legacy-import-progress")).not_to_be_visible()
            expect(submit).to_be_disabled()
            expect(form.get_by_role("link", name="Reload page")).to_be_visible()
            assert len(projects.list()) == 1
            page.get_by_role("link", name="View projects").click()
            expect(page.locator(".project-card")).to_have_count(1)
            page.wait_for_load_state("networkidle")
            assert server.lifecycle.request_close()
        finally:
            proceed.set()
            browser.close()


@pytest.mark.browser
def test_revision_history_restores_new_revision(live_url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("button", name="+ New project").click()
            dialog = page.get_by_role("dialog", name="Create project")
            dialog.get_by_label("Package name").fill("Revision demo")
            dialog.get_by_role("button", name="Create project").click()
            page.get_by_role("button", name="New folder", exact=True).click()
            folder = page.get_by_role("dialog", name="Create folder")
            folder.get_by_label("Folder name").fill("NewFolder")
            folder.get_by_role("button", name="Create folder").click()
            page.get_by_role("link", name="Revision history").click()
            expect(page.get_by_role("heading", name="Revision history")).to_be_visible()
            page.get_by_role("link", name="Compare / restore").click()
            expect(page.get_by_text("Removed: 1")).to_be_visible()
            page.get_by_label("Restore revision 1 as a new revision").check()
            page.get_by_role("button", name="Restore revision").click()
            expect(page.get_by_text("Revision 3", exact=True)).to_be_visible()
            page.get_by_role("link", name="Revision history").click()
            expect(page.get_by_text("Current revision 3")).to_be_visible()
            expect(page.get_by_role("link", name="Compare / restore")).to_have_count(2)
        finally:
            browser.close()


@pytest.mark.browser
def test_merge_update_workflow(live_url: str, tmp_path: Path) -> None:
    from zipfile import ZipFile

    hotfix = tmp_path / "hotfix.zip"
    with ZipFile(hotfix, "w") as archive:
        archive.writestr("Wrapper/change.txt", b"new")
        archive.writestr("Wrapper/added.txt", b"added")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("button", name="+ New project").click()
            dialog = page.get_by_role("dialog", name="Create project")
            dialog.get_by_label("Package name").fill("Merge Demo")
            dialog.get_by_role("button", name="Create project").click()
            expect(page.get_by_role("heading", name="Merge Demo")).to_be_visible()
            page.locator("#file-picker").set_input_files(
                {"name": "change.txt", "mimeType": "text/plain", "buffer": b"old"}
            )
            expect(page.get_by_text("Revision 2", exact=True)).to_be_visible()
            page.get_by_role("link", name="Merge update").click()
            page.locator("#merge-files").set_input_files(str(hotfix))
            page.get_by_role("button", name="Load update").click()
            expect(page.get_by_role("heading", name="Map update paths")).to_be_visible()
            page.get_by_label("Source folder", exact=True).select_option("Wrapper")
            page.get_by_role("button", name="Review update").click()
            expect(page.get_by_role("heading", name="Review update")).to_be_visible()
            page.get_by_role("checkbox", name="Replace (otherwise keep)").check()
            page.get_by_label("Version of merged package").fill("2.0")
            page.get_by_role("button", name="Publish merged revision").click()
            expect(
                page.get_by_text("Update merged as a new revision. Nothing was deployed.")
            ).to_be_visible()
            expect(page.get_by_text("Revision 3", exact=True)).to_be_visible()
            expect(page.get_by_label("Version", exact=True)).to_have_value("2.0")
        finally:
            browser.close()


@pytest.mark.browser
def test_repair_zip_workflow(live_url: str, tmp_path: Path) -> None:
    from zipfile import ZipFile

    broken = tmp_path / "broken.zip"
    with ZipFile(broken, "w") as archive:
        archive.writestr("Wrapper/Mods/file.txt", b"payload")
        archive.writestr("Other/ignored.txt", b"ignore")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("link", name="Inspect / repair ZIP").click()
            page.get_by_label("ZIP archive").set_input_files(str(broken))
            page.get_by_role("button", name="Inspect archive").click()
            expect(page.get_by_role("heading", name="Archive diagnosis")).to_be_visible()
            page.get_by_label("Source folder").select_option("Wrapper")
            page.get_by_label("Package name").fill("Repaired")
            page.get_by_label("Version", exact=True).fill("2.0")
            page.get_by_role("button", name="Preview repair").click()
            expect(page.get_by_role("heading", name="Review repaired package")).to_be_visible()
            expect(page.get_by_text("Repaired/Mods/file.txt", exact=True)).to_be_visible()
            expect(page.get_by_text("Other/ignored.txt", exact=True)).to_be_visible()
            page.get_by_label("I approve this mapping and the exclusions shown above.").check()
            page.get_by_role("button", name="Create repaired project").click()
            expect(page.get_by_role("heading", name="Repaired", exact=True)).to_be_visible()
            expect(
                page.get_by_text("Repaired package created. Original ZIP unchanged.")
            ).to_be_visible()
        finally:
            browser.close()


@pytest.mark.browser
def test_template_library_workflow(live_url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("link", name="Templates", exact=True).click()
            page.get_by_role("link", name="+ New template").click()
            page.get_by_label("Template name", exact=True).fill("Aircraft starter")
            page.get_by_label("Package name", exact=True).fill("Aircraft")
            page.get_by_label("Version", exact=True).fill("1.0")
            page.get_by_label("Folder skeleton (optional)").fill("Mods/aircraft")
            page.get_by_role("button", name="Save template", exact=True).click()
            expect(page.get_by_role("heading", name="Aircraft starter")).to_be_visible()
            expect(page.get_by_text("Mods/aircraft/", exact=True)).to_be_visible()
            page.get_by_label("Package name", exact=True).fill("Aircraft instance")
            page.get_by_label("Version", exact=True).fill("2.0")
            page.get_by_role("button", name="Create project from template").click()
            expect(page.get_by_role("heading", name="Aircraft instance")).to_be_visible()
            expect(page.get_by_text("Revision 1", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Download ZIP")).to_be_disabled()
            page.get_by_role("link", name="Save as template").click()
            expect(page.get_by_role("heading", name="Save as template")).to_be_visible()
            page.get_by_label("Template name", exact=True).fill("Second starter")
            page.get_by_role("button", name="Save template").click()
            expect(page.get_by_role("heading", name="Second starter")).to_be_visible()
            page.get_by_label(
                "Delete this template permanently. Projects created from it will remain."
            ).check()
            page.get_by_role("button", name="Delete template", exact=True).click()
            expect(page.get_by_role("heading", name="Package templates")).to_be_visible()
            expect(page.get_by_role("link", name="Aircraft starter")).to_be_visible()
            expect(page.get_by_role("link", name="Second starter")).to_have_count(0)
        finally:
            browser.close()


@pytest.mark.browser
def test_batch_duplicate_workflow(live_url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            for name in ("Batch One", "Batch Two"):
                page.get_by_role("button", name="+ New project").click()
                dialog = page.get_by_role("dialog", name="Create project")
                dialog.get_by_label("Package name").fill(name)
                dialog.get_by_role("button", name="Create project").click()
                expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
                page.goto(live_url)
            page.get_by_role("link", name="Batch operations", exact=True).last.click()
            page.get_by_label("Operation").select_option("duplicate")
            page.get_by_label("Batch One", exact=True).check()
            page.get_by_label("Batch Two", exact=True).check()
            page.get_by_role("button", name="Review batch").click()
            expect(page.get_by_role("heading", name="Review batch")).to_be_visible()
            page.get_by_label("Run this batch on the selected revisions.").check()
            page.get_by_role("button", name="Start batch").click()
            expect(page.get_by_role("link", name="Open duplicate")).to_have_count(2)
            page.get_by_label("Discard batch results and staged ZIPs", exact=False).check()
            page.get_by_role("button", name="Discard batch").click()
            expect(page.get_by_role("heading", name="Batch operations")).to_be_visible()
            page.get_by_role("link", name="Back to projects").click()
            expect(page.locator(".project-card")).to_have_count(4)
        finally:
            browser.close()


@pytest.mark.browser
def test_schema_manager_lifecycle(live_url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("link", name="Schema Manager", exact=True).last.click()
            expect(page.get_by_role("heading", name="Schema Manager")).to_be_visible()
            builtin = page.get_by_role("row").filter(has_text="builtin-dcs-aircraft")
            expect(builtin.get_by_role("link", name="Edit")).to_have_count(0)
            builtin.get_by_role("link", name="Duplicate").click()
            expect(page.get_by_label("Relative prefix (optional)")).to_have_value("Mods/aircraft")
            page.get_by_label("Schema ID").fill("aircraft-copy")
            page.get_by_label("Schema label").fill("Aircraft copy")
            page.get_by_role("button", name="Save schema").click()
            custom = page.get_by_role("row").filter(has_text="aircraft-copy")
            expect(custom).to_have_count(1)
            custom.get_by_role("link", name="Edit").click()
            page.get_by_label("Relative prefix (optional)").fill("Mods/custom")
            page.get_by_role("button", name="Save new version").click()
            expect(custom).to_have_count(2)
            older = custom.filter(has_text="Mods/aircraft")
            older.get_by_role("link", name="Delete").click()
            page.get_by_label("Delete this schema version.").check()
            page.get_by_role("button", name="Delete version").click()
            expect(custom).to_have_count(1)
            expect(custom).to_contain_text("Mods/custom")
            expect(builtin).to_contain_text("Mods/aircraft")
        finally:
            browser.close()


@pytest.mark.browser
def test_schema_repair_import_to_download(live_url: str, tmp_path: Path) -> None:
    from zipfile import ZipFile

    raw = tmp_path / "F-8E-Crusader.zip"
    with ZipFile(raw, "w") as zipped:
        zipped.writestr("F-8E-Crusader/entry.lua", b"original")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("link", name="Inspect / repair ZIP").click()
            page.get_by_label("ZIP archive").set_input_files(str(raw))
            page.get_by_role("button", name="Inspect archive").click()
            expect(page.get_by_role("heading", name="Archive diagnosis")).to_be_visible()
            page.get_by_label("Source folder").select_option("/")
            page.get_by_label("Layout schema (optional)").select_option("builtin-dcs-aircraft:1")
            expect(page.get_by_label("Destination profile")).to_have_value("saved_games")
            page.get_by_role("button", name="Preview repair").click()
            expect(
                page.get_by_text("Mapping needs attention. No project can be created yet.")
            ).to_be_visible()
            expect(page.get_by_role("button", name="Create repaired project")).to_have_count(0)
            page.get_by_role("link", name="Revise mapping").click()
            page.get_by_role("button", name="Use suggested mapping").click()
            expect(page.get_by_label("Explicit path mappings (optional)")).to_have_value(
                "/ => Mods/aircraft"
            )
            page.get_by_role("button", name="Preview repair").click()
            expect(
                page.get_by_text("F-8E-Crusader/Mods/aircraft/F-8E-Crusader/entry.lua", exact=True)
            ).to_be_visible()
            page.get_by_label("I approve this mapping and the exclusions shown above.").check()
            page.get_by_role("button", name="Create repaired project").click()
            expect(page.get_by_role("heading", name="F-8E-Crusader", exact=True)).to_be_visible()
            with page.expect_download() as result:
                page.get_by_role("button", name="Download ZIP").click()
            output = tmp_path / "corrected.zip"
            result.value.save_as(output)
            with ZipFile(output) as zipped:
                assert (
                    zipped.read("F-8E-Crusader/Mods/aircraft/F-8E-Crusader/entry.lua")
                    == b"original"
                )
            with ZipFile(raw) as zipped:
                assert zipped.read("F-8E-Crusader/entry.lua") == b"original"
        finally:
            browser.close()


@pytest.mark.browser
def test_editor_review_and_apply_schema(live_url: str, tmp_path: Path) -> None:
    from zipfile import ZipFile

    folder = tmp_path / "Jet"
    folder.mkdir()
    (folder / "entry.lua").write_bytes(b"original")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("button", name="+ New project").click()
            dialog = page.get_by_role("dialog", name="Create project")
            dialog.get_by_label("Package name").fill("Jet")
            dialog.get_by_label("Destination profile").select_option("saved_games")
            dialog.get_by_role("button", name="Create project").click()
            page.locator("#folder-picker").set_input_files(str(folder))
            expect(page.get_by_text("Revision 2", exact=True)).to_be_visible()
            page.get_by_role("link", name="Review layout").click()
            page.get_by_label("Layout schema", exact=True).select_option("builtin-dcs-aircraft:1")
            page.get_by_role("button", name="Preview layout").click()
            expect(page.get_by_text("Mapping needs attention.")).to_be_visible()
            expect(page.get_by_role("button", name="Apply reviewed layout")).to_have_count(0)
            page.get_by_role("button", name="Use suggested mapping").click()
            page.get_by_role("button", name="Preview layout").click()
            expect(page.get_by_text("Jet/Mods/aircraft/Jet/entry.lua", exact=True)).to_be_visible()
            page.get_by_label("I approve this layout and want to create a new revision.").check()
            page.get_by_role("button", name="Apply reviewed layout").click()
            expect(page.get_by_text("Revision 3", exact=True)).to_be_visible()
            expect(page.get_by_text("DCS Aircraft (Saved Games) · v1", exact=True)).to_be_visible()
            with page.expect_download() as result:
                page.get_by_role("button", name="Download ZIP").click()
            output = tmp_path / "corrected.zip"
            result.value.save_as(output)
            with ZipFile(output) as zipped:
                assert zipped.read("Jet/Mods/aircraft/Jet/entry.lua") == b"original"
            page.get_by_role("link", name="Revision history").click()
            expect(page.get_by_role("cell", name="DCS Aircraft (Saved Games) · v1")).to_be_visible()
        finally:
            browser.close()


@pytest.mark.browser
def test_migrate_deployed_package_and_safe_redeploy(live_url: str, tmp_path: Path) -> None:
    destination = tmp_path / "saved_games"
    destination.mkdir()
    folder = tmp_path / "Jet"
    folder.mkdir()
    (folder / "entry.lua").write_bytes(b"original")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=environ.get("OVGME_TEST_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page.goto(live_url)
            page.get_by_role("button", name="+ New project").click()
            dialog = page.get_by_role("dialog", name="Create project")
            dialog.get_by_label("Package name").fill("Jet")
            dialog.get_by_label("Destination profile").select_option("saved_games")
            dialog.get_by_label("Base directory (optional)").fill(str(destination))
            dialog.get_by_role("button", name="Create project").click()
            page.locator("#folder-picker").set_input_files(str(folder))
            expect(page.get_by_text("Revision 2", exact=True)).to_be_visible()

            # Deploy legacy unwrapped layout from dashboard.
            page.get_by_role("link", name="← All projects").click()
            card = page.locator(".project-card").filter(has_text="Jet")
            card.get_by_role("button", name="Deploy").click()
            deploy_dialog = page.get_by_role("dialog", name="Deploy mod")
            expect(deploy_dialog.get_by_text("Review complete")).to_be_visible()
            deploy_dialog.get_by_role("button", name="Deploy").click()
            expect(card.get_by_text("Deployed", exact=True)).to_be_visible()
            assert (destination / "Jet" / "entry.lua").read_bytes() == b"original"

            # Migrate layout while deployed; active deployment stays intact.
            card.get_by_role("link", name="Open project").click()
            page.get_by_role("link", name="Review layout").click()
            expect(page.get_by_text("Active deployment (Revision 2", exact=False)).to_be_visible()
            page.get_by_label("Layout schema", exact=True).select_option("builtin-dcs-aircraft:1")
            page.get_by_role("button", name="Preview layout").click()
            page.get_by_role("button", name="Use suggested mapping").click()
            page.get_by_role("button", name="Preview layout").click()
            page.get_by_label("I approve this layout and want to create a new revision.").check()
            page.get_by_role("button", name="Apply reviewed layout").click()
            expect(page.get_by_text("Revision 3", exact=True)).to_be_visible()
            assert (destination / "Jet" / "entry.lua").read_bytes() == b"original"
            assert not (destination / "Mods" / "aircraft" / "Jet" / "entry.lua").exists()

            # Dashboard shows Project changed; remove old deployment, then deploy migrated revision.
            page.get_by_role("link", name="← All projects").click()
            expect(card.get_by_text("Project changed")).to_be_visible()
            card.get_by_role("button", name="Remove").click()
            page.get_by_role("dialog", name="Remove mod").get_by_role(
                "button", name="Remove"
            ).click()
            expect(card.get_by_text("Not deployed")).to_be_visible()
            assert not (destination / "Jet" / "entry.lua").exists()

            card.get_by_role("button", name="Deploy").click()
            expect(deploy_dialog.get_by_text("Review complete")).to_be_visible()
            deploy_dialog.get_by_role("button", name="Deploy").click()
            expect(card.get_by_text("Deployed", exact=True)).to_be_visible()
            assert (
                destination / "Mods" / "aircraft" / "Jet" / "entry.lua"
            ).read_bytes() == b"original"
        finally:
            browser.close()
