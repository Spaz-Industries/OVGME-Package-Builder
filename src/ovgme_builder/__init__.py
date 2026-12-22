"""Application package; importing the package engine does not load Flask."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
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

    from ovgme_builder.web import bp

    app = Flask(__name__)
    app.config.from_mapping(PROJECT_DATA_ROOT=Path(app.instance_path) / "projects")
    if config is not None:
        app.config.update(config)
    app.extensions["ovgme_projects"] = create_project_service(Path(app.config["PROJECT_DATA_ROOT"]))
    app.register_blueprint(bp)
    return app
