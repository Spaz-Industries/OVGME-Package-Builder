"""Loopback server and shutdown guard shared by the desktop and browser modes."""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterable, Iterator
from threading import Event, Lock, Thread
from typing import Any, cast

from flask import Flask

# waitress has no published type annotations.
from waitress import create_server
from waitress.wasyncore import close_all

from ovgme_builder.application.batch_jobs import BatchJobs
from ovgme_builder.application.deployment_jobs import DeploymentJobs
from ovgme_builder.domain.paths import PackageError


class _GuardedResponse:
    """Release the request count even if application response cleanup fails."""

    def __init__(self, response: Any, finished: Callable[[], None]) -> None:
        self._response = response
        self._finished = finished
        self._closed = False

    def __iter__(self) -> Iterator[bytes]:
        return cast(Iterator[bytes], iter(self._response))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            close = getattr(self._response, "close", None)
            if close is not None:
                close()
        finally:
            self._finished()


class DesktopLifecycle:
    """Never tear down a running deployment or an in-flight local request."""

    def __init__(self, busy: Callable[[], bool]) -> None:
        self._busy = busy
        self._lock = Lock()
        self._active = 0
        self._closing = False
        self.closed = Event()

    def request_close(self, *, from_request: bool = False) -> bool:
        with self._lock:
            if self._closing:
                return True
            if self._active > int(from_request) or self._busy():
                return False
            self._closing = True
            if self._active == 0:
                self.closed.set()
            return True

    def _finished(self) -> None:
        with self._lock:
            self._active -= 1
            if self._closing and not self._active:
                self.closed.set()

    def wrap(self, app: Any) -> Any:
        def guarded(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
            with self._lock:
                if self._closing:
                    start_response("503 Service Unavailable", [("Content-Type", "text/plain")])
                    return [b"Application is closing."]
                self._active += 1
            try:
                response = app(environ, start_response)
                return _GuardedResponse(response, self._finished)
            except BaseException:
                self._finished()
                raise

        return guarded


def configure_desktop(app: Flask) -> DesktopLifecycle:
    jobs = cast(DeploymentJobs, app.extensions["ovgme_deployment_jobs"])
    batches = cast(BatchJobs, app.extensions["ovgme_batch_jobs"])
    lifecycle = DesktopLifecycle(lambda: jobs.active() is not None or batches.busy())
    app.config["DESKTOP_MODE"] = True
    app.extensions["ovgme_desktop_lifecycle"] = lifecycle
    app.wsgi_app = lifecycle.wrap(app.wsgi_app)  # type: ignore[method-assign]
    return lifecycle


def _bound_socket(preferred_port: int) -> socket.socket:
    """Reserve the chosen port atomically rather than probing and reopening it."""
    for port in dict.fromkeys((preferred_port, 0)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", port))
            sock.listen(socket.SOMAXCONN)
            return sock
        except OSError:
            sock.close()
            if port == 0:
                raise
    raise PackageError("Could not bind a local server.")  # pragma: no cover


class LocalServer:
    """One Waitress instance; no network exposure, debug mode, or fixed-port assumption."""

    def __init__(self, app: Flask, preferred_port: int = 0) -> None:
        self.lifecycle = configure_desktop(app)
        self._channels: dict[int, Any] = {}
        reserved = _bound_socket(preferred_port)
        self.port = int(reserved.getsockname()[1])
        self.url = f"http://127.0.0.1:{self.port}/"
        try:
            self._server = create_server(
                app,
                sockets=[reserved],
                map=self._channels,
                threads=4,
                max_request_body_size=int(app.config["MAX_CONTENT_LENGTH"]),
                expose_tracebacks=False,
            )
        except BaseException:
            reserved.close()
            raise
        self._thread = Thread(target=self._server.run, name="ovgme-local-server", daemon=True)

    def __enter__(self) -> LocalServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        # If the GUI was unexpectedly closed, give ongoing work a safe completion boundary.
        while not self.lifecycle.request_close():
            self.lifecycle.closed.wait(0.1)
        self.lifecycle.closed.wait()
        self._server.task_dispatcher.shutdown()
        self._server.trigger.pull_trigger(lambda: close_all(map=self._channels, ignore_all=True))
        self._thread.join(5)
        if self._thread.is_alive():
            raise RuntimeError("The local server did not stop.")
