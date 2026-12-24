import json
import socket
import struct
import sys
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from ovgme_builder import create_app, desktop
from ovgme_builder.app_version import application_version
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.desktop_server import DesktopLifecycle, LocalServer, configure_desktop
from ovgme_builder.desktop_workspace import (
    Workspace,
    desktop_state_root,
    save_workspace,
    select_workspace,
    single_instance,
)
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.project import DestinationDetails
from scripts.make_icon import write_icon


def test_default_workspace_and_restart(tmp_path: Path) -> None:
    state = tmp_path / "desktop"
    with single_instance(state):
        workspace = select_workspace(state)
        assert workspace == Workspace(state / "projects")
        create_app({"PROJECT_DATA_ROOT": workspace.root})
        save_workspace(state, Workspace(workspace.root, 54321))
        assert select_workspace(state) == Workspace(workspace.root, 54321)
        with pytest.raises(PackageError, match="already running"), single_instance(state):
            pytest.fail("second instance acquired the lock")
    with single_instance(state):
        assert select_workspace(state).root == workspace.root
    (workspace.root / "projects.sqlite3").unlink()
    with pytest.raises(PackageError, match="containing projects.sqlite3"):
        select_workspace(state)


def test_adopt_existing_deployed_project(tmp_path: Path) -> None:
    private = tmp_path / "legacy"
    target = tmp_path / "target"
    target.mkdir()
    original = target / "original.txt"
    original.write_bytes(b"original")
    app = create_app({"PROJECT_DATA_ROOT": private})
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    deployment = cast(DeploymentService, app.extensions["ovgme_deployments"])
    project = projects.create(
        PackageMetadata("Example", TargetProfile.GENERIC, "1.0"),
        destination=DestinationDetails("Target", str(target)),
    )
    project = projects.add_file(project.id, project.revision, "original.txt", BytesIO(b"mod"), 3)
    deployment.deploy(project.id, project.revision)
    record = deployment.list()[project.id]
    assert original.read_bytes() == b"mod"
    state = tmp_path / "desktop"
    with single_instance(state):
        selected = select_workspace(state, private)
        assert selected.root == private.resolve()
        save_workspace(state, Workspace(selected.root, 54321))
        assert not (state / "projects").exists()
    restarted = create_app({"PROJECT_DATA_ROOT": select_workspace(state).root})
    saved = cast(ProjectService, restarted.extensions["ovgme_projects"])
    deployed = cast(DeploymentService, restarted.extensions["ovgme_deployments"])
    assert saved.get(project.id) == project
    assert deployed.list()[project.id] == record
    another = tmp_path / "another"
    create_app({"PROJECT_DATA_ROOT": another})
    with pytest.raises(PackageError, match="already configured"):
        select_workspace(state, another)
    deployed.remove(project.id, record.id)
    assert original.read_bytes() == b"original"


def test_workspace_refuses_missing_payload_and_existing_default(tmp_path: Path) -> None:
    private = tmp_path / "legacy"
    app = create_app({"PROJECT_DATA_ROOT": private})
    projects = cast(ProjectService, app.extensions["ovgme_projects"])
    project = projects.create(PackageMetadata("Example", TargetProfile.GENERIC, "1"))
    state = tmp_path / "desktop"
    state.mkdir()
    default = select_workspace(state)
    create_app({"PROJECT_DATA_ROOT": default.root})
    with pytest.raises(PackageError, match="Cannot adopt"):
        select_workspace(state, private)
    payload = private / "payloads" / f"snapshot-{project.payload_id.hex}" / "payload"
    payload.rmdir()
    with pytest.raises(PackageError, match="incomplete"):
        select_workspace(state, private)


@pytest.mark.parametrize("settings", ["!", '{"root": 1}', '{"root":"x","port":65536}'])
def test_corrupt_settings_fail_closed(tmp_path: Path, settings: str) -> None:
    (tmp_path / "workspace.json").write_text(settings, encoding="utf-8")
    with pytest.raises(PackageError, match="settings are invalid"):
        select_workspace(tmp_path)
    assert not (tmp_path / "projects").exists()


def test_state_root_uses_per_user_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert desktop_state_root() == tmp_path / "OVGME Package Builder"


def test_lifecycle_honors_requests_and_active_job() -> None:
    busy = True
    lifecycle = DesktopLifecycle(lambda: busy)
    assert not lifecycle.request_close()
    busy = False
    statuses: list[str] = []

    def start_response(status: str, headers: Any) -> None:
        statuses.append(status)

    def app(environ: Any, start: Any) -> list[bytes]:
        start("200 OK", [])
        return [b"payload"]

    guarded = lifecycle.wrap(app)
    response = guarded({}, start_response)
    assert not lifecycle.request_close()
    assert lifecycle.request_close(from_request=True)
    assert not lifecycle.closed.is_set()
    assert list(response) == [b"payload"]
    response.close()
    assert lifecycle.closed.is_set()
    assert list(guarded({}, start_response)) == [b"Application is closing."]
    assert statuses == ["200 OK", "503 Service Unavailable"]


def test_exit_is_desktop_only_and_csrf_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path})
    client = app.test_client()
    home = client.get("/")
    assert b"Exit application" not in home.data
    home.close()
    with client.session_transaction() as session:
        token = session["csrf_token"]
    data = {"csrf_token": token, "confirm": "yes"}
    response = client.post("/desktop/exit", data=data)
    assert response.status_code == 404
    response.close()
    lifecycle = configure_desktop(app)
    response = client.get("/")
    assert b"Exit application" in response.data
    response.close()
    response = client.post("/desktop/exit", data={"confirm": "yes"})
    assert response.status_code == 403
    response.close()
    response = client.post("/desktop/exit", data={"csrf_token": token})
    assert response.status_code == 400
    response.close()
    jobs = app.extensions["ovgme_deployment_jobs"]
    with monkeypatch.context() as patches:
        patches.setattr(jobs, "active", lambda: object())
        response = client.post("/desktop/exit", data=data)
        assert response.status_code == 409
        response.close()
    with monkeypatch.context() as patches:
        batches = app.extensions["ovgme_batch_jobs"]
        patches.setattr(batches, "busy", lambda: True)
        response = client.post("/desktop/exit", data=data)
        assert response.status_code == 409
        response.close()
    response = client.post("/desktop/exit", data=data)
    assert response.status_code == 200
    assert b"Application closed" in response.data
    response.close()
    assert lifecycle.closed.is_set()


def test_loopback_port_collision_and_host_security(tmp_path: Path) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path})
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        preferred = occupied.getsockname()[1]
        with LocalServer(app, preferred) as server:
            assert server.port != preferred and server.port > 0
            assert server._server.adj.max_request_body_size == app.config["MAX_CONTENT_LENGTH"]
            opener = build_opener(ProxyHandler({}))
            with opener.open(server.url + "health", timeout=5) as response:
                assert json.load(response) == {"status": "ok"}
            with pytest.raises(HTTPError) as error:
                opener.open(Request(server.url, headers={"Host": "example.com"}), timeout=5)
            assert error.value.code == 400
            error.value.close()
        with pytest.raises(OSError), socket.create_connection(("127.0.0.1", server.port), 1):
            pytest.fail("server continued listening")


def test_launcher_runs_and_persists_actual_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "desktop"
    monkeypatch.setattr(desktop, "desktop_state_root", lambda: state)
    initialized: list[int] = []

    def show(server: LocalServer, location: Path, browser: bool) -> None:
        assert location == state and browser
        initialized.append(server.port)
        assert select_workspace(state).preferred_port == server.port
        assert server.lifecycle.request_close()

    monkeypatch.setattr(desktop, "_show_window", show)
    assert desktop.main(["--browser"]) == 0
    assert desktop.main(["--browser"]) == 0
    assert initialized[0] > 0 and initialized[1] > 0


def test_browser_fallback_and_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app({"PROJECT_DATA_ROOT": tmp_path})
    monkeypatch.setattr(desktop, "_webview2_available", lambda: True)

    def fail(server: LocalServer, state: Path) -> None:
        raise RuntimeError("No runtime")

    monkeypatch.setattr(desktop, "_native_window", fail)
    with LocalServer(app) as server:

        def open_url(url: str) -> bool:
            assert url == server.url
            assert server.lifecycle.request_close()
            return True

        monkeypatch.setattr(webbrowser, "open", open_url)
        desktop._show_window(server, tmp_path, False)
    with LocalServer(create_app({"PROJECT_DATA_ROOT": tmp_path})) as server:
        monkeypatch.setattr(webbrowser, "open", lambda url: False)
        with pytest.raises(PackageError, match="Could not open a browser"):
            desktop._show_window(server, tmp_path, True)


def test_headless_smoke_and_icon(tmp_path: Path) -> None:
    report = tmp_path / "smoke.json"
    assert desktop.main(["--smoke-test", str(report)]) == 0
    assert json.loads(report.read_text()) == {
        "status": "ok",
        "checks": 7,
        "version": application_version(),
    }
    assert desktop.main(["--smoke-test", str(tmp_path / "no" / "report")]) == 1
    icon = tmp_path / "icon.ico"
    write_icon(icon)
    data = icon.read_bytes()
    assert struct.unpack_from("<3H", data) == (0, 1, 7)
    for index, size in enumerate((16, 24, 32, 48, 64, 128, 256)):
        width, height, *_, length, offset = struct.unpack_from("<4B2H2I", data, 6 + 16 * index)
        assert (width or 256, height or 256) == (size, size)
        assert data[offset : offset + 8] == b"\x89PNG\r\n\x1a\n"
        assert offset + length <= len(data)


def test_webview2_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="linux"))
    assert not desktop._webview2_available()
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="win32"))
    installed: dict[int, str] = {2: "125.0.1"}

    def open_key(hive: int, path: str, reserved: int, access: int) -> Any:
        if hive not in installed:
            raise FileNotFoundError
        return nullcontext(hive)

    registry = SimpleNamespace(
        HKEY_CURRENT_USER=1,
        HKEY_LOCAL_MACHINE=2,
        KEY_READ=1,
        KEY_WOW64_32KEY=2,
        OpenKey=open_key,
        QueryValueEx=lambda hive, value: (installed[hive], 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert desktop._webview2_available()
    installed[2] = "0.0.0.0"
    assert not desktop._webview2_available()
    installed[1] = "125.0.0"
    assert desktop._webview2_available()


def test_native_close_veto_and_safe_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[Callable[[], bool]] = []
    notifications: list[str] = []
    destroyed: list[bool] = []
    settings: dict[str, bool] = {}
    window = SimpleNamespace(
        events=SimpleNamespace(closing=events),
        destroy=lambda: destroyed.append(True),
    )

    class Closing:
        def __iadd__(self, handler: Callable[[], bool]) -> "Closing":
            events.append(handler)
            return self

    window.events.closing = Closing()
    app = create_app({"PROJECT_DATA_ROOT": tmp_path / "projects"})
    jobs = app.extensions["ovgme_deployment_jobs"]

    def start(watch: Callable[[], None], **kwargs: Any) -> None:
        assert kwargs["gui"] == "edgechromium"
        assert kwargs["private_mode"] is False
        with monkeypatch.context() as patches:
            patches.setattr(jobs, "active", lambda: object())
            assert events[0]() is False
            assert notifications == [desktop.BUSY_MESSAGE]
        assert server.lifecycle.request_close()
        watch()
        assert destroyed == [True]
        assert events[0]() is True

    fake = SimpleNamespace(
        settings=settings, create_window=lambda *args, **kwargs: window, start=start
    )
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(desktop, "_notify", notifications.append)
    with LocalServer(app) as server:
        desktop._native_window(server, tmp_path)
    assert settings["ALLOW_DOWNLOADS"] is True
    assert settings["ALLOW_FILE_URLS"] is False


def test_lifecycle_releases_busy_state_if_response_cleanup_fails() -> None:
    lifecycle = DesktopLifecycle(lambda: False)

    class BrokenResponse:
        def __iter__(self) -> Iterator[bytes]:
            yield b"complete"

        def close(self) -> None:
            raise OSError("response cleanup failed")

    guarded = lifecycle.wrap(lambda environ, start: BrokenResponse())
    result = guarded({}, lambda *args: None)
    assert list(result) == [b"complete"]
    assert not lifecycle.request_close()
    with pytest.raises(OSError, match="response cleanup"):
        result.close()
    result.close()  # A second close is harmless and does not underflow the counter.
    assert lifecycle.request_close()
    assert lifecycle.closed.is_set()
