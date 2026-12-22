"""Application package; importing the package engine does not load Flask."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from secrets import token_hex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from flask import Flask

    from ovgme_builder.application.projects import ProjectService
    from ovgme_builder.domain.limits import ArchiveLimits


def create_project_service(root: Path, limits: ArchiveLimits | None = None) -> ProjectService:
    """Compose the local project service with a private, dedicated data root."""
    from ovgme_builder.application.packages import PackageService
    from ovgme_builder.application.projects import ProjectService
    from ovgme_builder.infrastructure.project_storage import FileProjectStorage
    from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository
    from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine

    engine = ZipPackageEngine(limits)
    service = ProjectService(
        SQLiteProjectRepository(root / "projects.sqlite3"),
        FileProjectStorage(root / "payloads", limits),
        PackageService(engine.preview, engine.export, engine.import_archive),
    )
    service.recover()
    return service


def create_app(config: Mapping[str, object] | None = None) -> Flask:
    """Create an independent application instance."""
    from flask import Flask

    from ovgme_builder.domain.limits import ArchiveLimits
    from ovgme_builder.web import bp

    app = Flask(__name__)
    app.config.from_mapping(
        PROJECT_DATA_ROOT=Path(app.instance_path) / "projects",
        ARCHIVE_LIMITS=ArchiveLimits(),
        SECRET_KEY=token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        TRUSTED_HOSTS=["127.0.0.1", "localhost", "[::1]"],
        MAX_FORM_MEMORY_SIZE=2 * 1024 * 1024,
    )
    if config is not None:
        app.config.update(config)
    limits = app.config["ARCHIVE_LIMITS"]
    if app.config["MAX_CONTENT_LENGTH"] is None:
        app.config["MAX_CONTENT_LENGTH"] = (
            max(limits.max_archive_bytes, limits.max_total_bytes) + 16 * 1024 * 1024
        )
    if config is None or "MAX_FORM_PARTS" not in config:
        # Uploads send one file and one relative-path field per file.
        app.config["MAX_FORM_PARTS"] = 2 * limits.max_entries + 2
    app.extensions["ovgme_projects"] = create_project_service(
        Path(app.config["PROJECT_DATA_ROOT"]), limits
    )
    app.register_blueprint(bp)
    return app
