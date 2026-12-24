"""Packaged Windows entry point; the Flask application is not rewritten."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.request import ProxyHandler, build_opener

from ovgme_builder import create_app
from ovgme_builder.app_version import application_version
from ovgme_builder.branding import APP_LOGO, APP_NAME
from ovgme_builder.desktop_server import LocalServer
from ovgme_builder.desktop_workspace import (
    Workspace,
    desktop_state_root,
    save_workspace,
    select_workspace,
    single_instance,
)
from ovgme_builder.domain.paths import PackageError

_log = logging.getLogger(__name__)
BUSY_MESSAGE = "An operation is still running. Wait for it or cancel it before closing."


def _notify(message: str) -> None:
    if sys.platform == "win32":  # Native error dialog also works in a windowed EXE.
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x40)
    else:
        print(message, file=sys.stderr)


def _webview2_available() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    # Microsoft Evergreen runtime registration, on either per-user or machine scope.
    path = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY) as key:
                value, _ = winreg.QueryValueEx(key, "pv")
                if isinstance(value, str) and value.strip() not in ("", "0.0.0.0"):
                    return True
        except OSError:
            continue
    return False


def _native_window(server: LocalServer, state: Path) -> None:
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    window = webview.create_window(
        APP_NAME, server.url, width=1440, height=900, min_size=(800, 600)
    )
    if window is None:
        raise RuntimeError("Could not create a desktop window.")
    native_closing = Event()

    def closing() -> bool:
        native_closing.set()
        if server.lifecycle.request_close():
            return True
        native_closing.clear()
        _notify(BUSY_MESSAGE)
        return False

    def watch_exit() -> None:
        server.lifecycle.closed.wait()
        if not native_closing.is_set():
            window.destroy()

    window.events.closing += closing
    webview.start(
        watch_exit,
        gui="edgechromium",
        debug=False,
        private_mode=False,
        storage_path=str(state / "webview"),
    )


def _show_window(server: LocalServer, state: Path, browser: bool) -> None:
    if not browser and _webview2_available():
        try:
            _native_window(server, state)
            return
        except Exception:
            _log.exception("WebView2 startup failed; using browser mode.")
            if server.lifecycle.closed.is_set():
                return
    elif not browser:
        _log.info("WebView2 unavailable; using browser mode.")
    if not webbrowser.open(server.url):
        raise PackageError(
            f"Could not open a browser. Start with a browser installed: {server.url}"
        )
    server.lifecycle.closed.wait()


def run_desktop(state: Path, adopt: Path | None, browser: bool) -> None:
    with single_instance(state):
        logging.basicConfig(
            filename=state / "desktop.log",
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
        )
        workspace = select_workspace(state, adopt)
        app = create_app({"PROJECT_DATA_ROOT": workspace.root})
        with LocalServer(app, workspace.preferred_port) as server:
            save_workspace(state, Workspace(workspace.root, server.port))
            _show_window(server, state, browser)


def smoke_test(report: Path) -> None:
    """Test the frozen executable's actual HTTP resources without touching user files."""
    version = application_version()
    with TemporaryDirectory(prefix="ovgme-desktop-smoke-") as folder:
        app = create_app({"PROJECT_DATA_ROOT": Path(folder) / "projects"})
        with LocalServer(app) as server:
            opener = build_opener(ProxyHandler({}))
            for path, marker in (
                ("health", b'"status":"ok"'),
                ("", APP_NAME.encode()),
                (f"static/{APP_LOGO}", b"\x89PNG\r\n\x1a\n"),
                ("about", f"Version {version} ".encode()),
                ("static/app.css", b".project-card"),
                ("static/app.js", b"initDeploymentProgress"),
                ("static/vendor/bootstrap.min.css", b"Bootstrap"),
            ):
                with opener.open(server.url + path, timeout=10) as response:
                    if response.status != 200 or marker not in response.read():
                        raise RuntimeError(f"Frozen desktop smoke check failed: {path}")
    report.write_text(
        json.dumps({"status": "ok", "checks": 7, "version": version}), encoding="utf-8"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--browser", action="store_true", help="Open the default browser instead.")
    parser.add_argument(
        "--adopt-workspace", type=Path, help="Use an existing workspace in place on first launch."
    )
    parser.add_argument(
        "--smoke-test", type=Path, help="Run isolated headless packaged smoke checks."
    )
    args = parser.parse_args(argv)
    try:
        if args.smoke_test is not None:
            smoke_test(args.smoke_test)
        else:
            run_desktop(desktop_state_root(), args.adopt_workspace, args.browser)
    except Exception as error:
        _log.exception("Desktop startup or shutdown failed.")
        if args.smoke_test is None:
            _notify(str(error))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
