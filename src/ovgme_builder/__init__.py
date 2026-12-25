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
    from ovgme_builder.infrastructure.project_storage import FileProjectStorage
    from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository


def create_project_service(root: Path, limits: ArchiveLimits | None = None) -> ProjectService:
    """Compose the local project service with a private, dedicated data root."""
    return _compose(root, limits)[0]


def _compose(
    root: Path,
    limits: ArchiveLimits | None,
) -> tuple[ProjectService, SQLiteProjectRepository, FileProjectStorage]:
    from ovgme_builder.application.packages import PackageService
    from ovgme_builder.application.projects import ProjectService
    from ovgme_builder.infrastructure.project_storage import FileProjectStorage
    from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository
    from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine

    engine = ZipPackageEngine(limits)
    repository = SQLiteProjectRepository(root / "projects.sqlite3")
    storage = FileProjectStorage(root / "payloads", limits)
    service = ProjectService(
        repository,
        storage,
        PackageService(engine.preview, engine.export, engine.import_archive),
        limits,
    )
    service.recover()
    return service, repository, storage


def create_app(config: Mapping[str, object] | None = None) -> Flask:
    """Create an independent application instance."""
    from flask import Flask

    from ovgme_builder.application.batch_jobs import BatchJobs
    from ovgme_builder.application.deployment_jobs import DeploymentJobs
    from ovgme_builder.application.deployments import DeploymentService
    from ovgme_builder.application.form_submissions import FormSubmissions
    from ovgme_builder.application.legacy_archives import LegacyArchives
    from ovgme_builder.application.merge_sessions import MergeSessions
    from ovgme_builder.application.repair_sessions import RepairSessions
    from ovgme_builder.application.schemas import SchemaCatalog
    from ovgme_builder.domain.limits import ArchiveLimits
    from ovgme_builder.infrastructure.deployment_files import DeploymentFiles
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
        app.config["MAX_FORM_PARTS"] = 2 * limits.max_entries + 8
    root = Path(app.config["PROJECT_DATA_ROOT"]).absolute()
    projects, repository, storage = _compose(root, limits)
    app.extensions["ovgme_projects"] = projects
    app.extensions["ovgme_schemas"] = SchemaCatalog(repository)
    app.extensions["ovgme_batch_jobs"] = BatchJobs(projects, limits.max_archive_bytes)
    app.extensions["ovgme_merge_sessions"] = MergeSessions()
    app.extensions["ovgme_repair_sessions"] = RepairSessions()
    app.extensions["ovgme_form_submissions"] = FormSubmissions()
    deployments = DeploymentService(
        repository,
        storage,
        DeploymentFiles(root, limits),
        root,
        limits,
    )
    app.extensions["ovgme_deployments"] = deployments
    app.extensions["ovgme_deployment_jobs"] = DeploymentJobs(deployments)
    app.extensions["ovgme_legacy"] = LegacyArchives(repository, projects, root, limits)
    app.register_blueprint(bp)
    return app
