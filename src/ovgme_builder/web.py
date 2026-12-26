"""Local HTTP adapter; package and project rules remain in application services."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from hmac import compare_digest
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from typing import IO, cast
from uuid import UUID, uuid4

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue
from itsdangerous import BadSignature, TimestampSigner
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from ovgme_builder.app_version import application_version
from ovgme_builder.application.batch_jobs import MAX_BATCH_ITEMS, BatchJobs
from ovgme_builder.application.deployment_jobs import DeploymentJobs, JobSnapshot
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.form_submissions import FormSubmissions, Submission
from ovgme_builder.application.legacy_archives import LegacyArchives
from ovgme_builder.application.merge_sessions import MergeSessions
from ovgme_builder.application.projects import ProjectService, layout_review_key
from ovgme_builder.application.repair_sessions import RepairSessions
from ovgme_builder.application.schemas import SchemaCatalog
from ovgme_builder.branding import APP_DESCRIPTION, APP_LOGO, APP_NAME, APP_TAGLINE
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, PayloadEntry, TargetProfile
from ovgme_builder.domain.paths import PackageError, validate_component
from ovgme_builder.domain.project import (
    DESTINATION_NAME_LIMIT,
    DESTINATION_ROOT_LIMIT,
    DestinationDetails,
    ProjectNotFound,
    RevisionConflict,
)
from ovgme_builder.domain.repair import metadata_candidates, plan_repair
from ovgme_builder.domain.schema_mapping import RootMapping
from ovgme_builder.domain.schemas import PackageSchema, SchemaConflict, SchemaNotFound
from ovgme_builder.domain.templates import TEMPLATE_LABEL_LIMIT
from ovgme_builder.domain.upload import UploadFile
from ovgme_builder.infrastructure.filesystem import copy_exact, hash_file, scan_payload
from ovgme_builder.infrastructure.repair_archive import inspect_repair, payload_fingerprint
from ovgme_builder.infrastructure.update_source import stage_files, stage_zip

bp = Blueprint("web", __name__)


def _projects() -> ProjectService:
    return cast(ProjectService, current_app.extensions["ovgme_projects"])


def _deployments() -> DeploymentService:
    return cast(DeploymentService, current_app.extensions["ovgme_deployments"])


def _jobs() -> DeploymentJobs:
    return cast(DeploymentJobs, current_app.extensions["ovgme_deployment_jobs"])


def _legacy() -> LegacyArchives:
    return cast(LegacyArchives, current_app.extensions["ovgme_legacy"])


def _limits() -> ArchiveLimits:
    return cast(ArchiveLimits, current_app.config["ARCHIVE_LIMITS"])


def _csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = token_urlsafe(32)
    return cast(str, session["csrf_token"])


def _submissions() -> FormSubmissions:
    return cast(FormSubmissions, current_app.extensions["ovgme_form_submissions"])


def _issue_submission(action: str) -> str:
    return _submissions().issue(_csrf_token(), action)


@contextmanager
def _claim_submission() -> Iterator[Submission]:
    with _submissions().claim(
        request.form.get("submission_id", ""), _csrf_token(), request.path
    ) as receipt:
        yield receipt


@bp.context_processor
def _template_context() -> dict[str, object]:
    return {
        "app_name": APP_NAME,
        "app_description": APP_DESCRIPTION,
        "app_tagline": APP_TAGLINE,
        "app_logo": APP_LOGO,
        "csrf_token": _csrf_token,
        "submission_token": _issue_submission,
        "archive_limits": _limits(),
        "target_profiles": tuple(TargetProfile),
        "default_target": TargetProfile.GENERIC.value,
        "destination_name_limit": DESTINATION_NAME_LIMIT,
        "destination_root_limit": DESTINATION_ROOT_LIMIT,
    }


@bp.before_request
def _local_and_csrf() -> None:
    if request.remote_addr not in {"127.0.0.1", "::1", "::ffff:127.0.0.1"}:
        abort(403, "The local workspace is available only on this computer.")
    if request.method == "POST":
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        if (
            not isinstance(expected, str)
            or not supplied.isascii()
            or not compare_digest(expected, supplied)
        ):
            abort(403, "Session expired or invalid request token. Reload the page and try again.")


@bp.after_app_request
def _security_headers(response: Response) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'"
    )
    return response


def _error(message: str, status: int) -> ResponseReturnValue:
    if request.accept_mimetypes.best == "application/json":
        return jsonify(error=message), status
    return render_template("error.html", message=message, status=status), status


@bp.errorhandler(PackageError)
def _package_error(error: PackageError) -> ResponseReturnValue:
    if isinstance(error, (ProjectNotFound, SchemaNotFound)):
        return _error(str(error), 404)
    if isinstance(error, (RevisionConflict, SchemaConflict)):
        return _error(str(error), 409)
    return _error(str(error), 400)


@bp.errorhandler(RequestEntityTooLarge)
def _request_too_large(error: RequestEntityTooLarge) -> ResponseReturnValue:
    size = request.content_length
    maximum = request.max_content_length
    if size is not None and maximum is not None and size > maximum:
        return _error(
            f"Upload request exceeds the size limit ({size:,} > {maximum:,} bytes). "
            "Reduce the package size or select a smaller archive.",
            413,
        )
    return _error(
        "Upload exceeds a request limit. "
        f"Maximum form parts: {request.max_form_parts}; "
        f"maximum text field bytes: {request.max_form_memory_size}; "
        f"maximum request bytes: {maximum}. Reduce the file count or request size.",
        413,
    )


@bp.errorhandler(HTTPException)
def _http_error(error: HTTPException) -> ResponseReturnValue:
    return _error(error.description or "Request failed.", error.code or 500)


@bp.errorhandler(OSError)
def _storage_error(error: OSError) -> ResponseReturnValue:
    current_app.logger.warning("Project storage operation failed (%s)", type(error).__name__)
    return _error("Storage operation failed. Check available disk space and try again.", 500)


def _target() -> TargetProfile:
    try:
        return TargetProfile(request.form.get("target", ""))
    except ValueError as error:
        raise PackageError("Select a destination profile.") from error


def _destination() -> DestinationDetails:
    return DestinationDetails(
        request.form.get("destination_name", "").strip() or None,
        request.form.get("destination_root", "").strip() or None,
    )


def _metadata() -> PackageMetadata:
    metadata = PackageMetadata(
        name=request.form.get("name", ""),
        target=_target(),
        version=request.form.get("version") or None,
        author=request.form.get("author") or None,
        description=request.form.get("description") or None,
    )
    for value in metadata.metadata_files().values():
        _limits().check_entry(len(value), len(value), metadata=True)
    return metadata


def _revision() -> int:
    try:
        return int(request.form.get("revision", ""))
    except ValueError as error:
        raise PackageError("A project revision is required. Reload the editor.") from error


def _confirm(message: str = "Confirm deletion before continuing.") -> None:
    if request.form.get("confirm") != "yes":
        raise PackageError(message)


def _stream_size(stream: IO[bytes]) -> int:
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    return size


def _editor_redirect(project_id: UUID, message: str) -> Response:
    flash(message, "success")
    return cast(Response, redirect(url_for("web.editor", project_id=project_id), code=303))


def _mutation_response(location: str) -> Response:
    if request.accept_mimetypes.best == "application/json":
        return jsonify(url=location)
    return cast(Response, redirect(location, code=303))


def _creation_response(project_id: UUID, message: str) -> Response:
    flash(message, "success")
    return _mutation_response(url_for("web.editor", project_id=project_id))


@bp.get("/")
def home() -> str:
    active_job = _jobs().active()
    if active_job is not None:
        return render_template("deployment_running.html", active_job=active_job)
    return render_template(
        "index.html", projects=_projects().list(), deployments=_deployments().list()
    )


@bp.get("/about")
def about() -> str:
    return render_template("about.html", app_version=application_version())


@bp.get("/legacy")
def legacy() -> str:
    identity = request.args.get("receipt")
    results = (
        _submissions().results(identity, _csrf_token(), url_for("web.legacy_import"))
        if identity
        else ()
    )
    return _legacy_page(results)


def _legacy_page(results: tuple[tuple[str, str], ...] = ()) -> str:
    value = _legacy().configured()
    try:
        archives = _legacy().list(value)
        error = None
    except (PackageError, OSError) as exception:
        archives = ()
        error = str(exception)
    return render_template(
        "legacy.html",
        directory=value,
        archives=archives,
        library_error=error,
        results=results,
    )


@bp.post("/legacy/browse")
def legacy_browse() -> Response:
    listing = _legacy().browse(request.form.get("path", ""))
    return jsonify(asdict(listing))


@bp.post("/legacy/settings")
def legacy_settings() -> Response:
    _legacy().configure(request.form.get("directory", "").strip())
    flash("Archive directory saved.", "success")
    return cast(Response, redirect(url_for("web.legacy"), code=303))


@bp.post("/legacy/import")
def legacy_import() -> Response:
    names = list(dict.fromkeys(request.form.getlist("archives")))
    if not names:
        raise PackageError("Select at least one archive to import.")
    if len(names) > 100:
        raise PackageError("Select no more than 100 archives at a time.")
    target, destination = _target(), _destination()
    expected = request.form.get("library_root", "")
    with _claim_submission() as receipt:
        results = []
        for name in names:
            try:
                project = _legacy().import_one(
                    name, target, destination, expected_directory=expected
                )
                message = f"Imported {project.metadata.name}."
                if Path(name).stem != project.metadata.name:
                    message += f" Used internal mod folder rather than ZIP filename ({name})."
                results.append(("success", message))
            except (PackageError, OSError) as error:
                results.append(("danger", f"Could not import {name}: {error}"))
        receipt.results = tuple(results)
    location = url_for("web.legacy", receipt=request.form["submission_id"])
    return _mutation_response(location)


@bp.post("/projects/<uuid:project_id>/comparison")
def comparison(project_id: UUID) -> Response:
    if _jobs().active() is not None:
        raise RevisionConflict("A mod operation is already running. Return to Projects.")
    result = _deployments().preview(
        project_id, _revision(), installed=request.form.get("mode") == "installed"
    )
    return jsonify(asdict(result))


@bp.post("/projects/<uuid:project_id>/deploy")
def deploy(project_id: UUID) -> ResponseReturnValue:
    _confirm("Confirm deployment before continuing.")
    revision = _revision()
    expected_review = request.form.get("review_token")
    if request.accept_mimetypes.best == "application/json":
        job = _jobs().start(project_id, revision, expected_review=expected_review)
        return _job_response(job)
    if _jobs().active() is not None:
        raise RevisionConflict("A mod operation is already running. Return to Projects.")
    _deployments().deploy(project_id, revision, expected_review=expected_review)
    flash("Mod deployed. Original files are backed up.", "success")
    return cast(Response, redirect(url_for("web.home"), code=303))


def _job_response(job: JobSnapshot) -> ResponseReturnValue:
    return jsonify(
        status_url=url_for("web.deployment_status", job_id=job.id),
        cancel_url=url_for("web.deployment_cancel", job_id=job.id),
    ), 202


@bp.get("/deployment-jobs/<uuid:job_id>")
def deployment_status(job_id: UUID) -> Response:
    return jsonify(asdict(_jobs().status(job_id)))


@bp.post("/deployment-jobs/<uuid:job_id>/cancel")
def deployment_cancel(job_id: UUID) -> Response:
    return jsonify(asdict(_jobs().cancel(job_id)))


@bp.get("/projects/<uuid:project_id>/removal-review/<uuid:identity>")
def removal_review(project_id: UUID, identity: UUID) -> ResponseReturnValue:
    if _jobs().active() is not None:
        raise RevisionConflict("A mod operation is already running. Return to Projects.")
    review = _deployments().removal_review(project_id, identity)
    return render_template(
        "removal_review.html", project=_projects().get(project_id), review=review
    )


@bp.post("/projects/<uuid:project_id>/undeploy")
def undeploy(project_id: UUID) -> ResponseReturnValue:
    _confirm("Confirm removal before continuing.")
    try:
        identity = UUID(request.form.get("deployment_id", ""))
    except ValueError as error:
        raise PackageError("Reload the dashboard before removing a deployment.") from error
    expected_review = request.form.get("removal_review") or None
    if request.accept_mimetypes.best == "application/json":
        return _job_response(
            _jobs().start_removal(project_id, identity, expected_review=expected_review)
        )
    if _jobs().active() is not None:
        raise RevisionConflict("A mod operation is already running. Return to Projects.")
    recovery = _deployments().remove(project_id, identity, expected_review=expected_review)
    flash("Mod removed and original files restored.", "success")
    if recovery is not None:
        flash(f"External changes saved to: {recovery}", "success")
    return cast(Response, redirect(url_for("web.home"), code=303))


@bp.post("/desktop/exit")
def desktop_exit() -> ResponseReturnValue:
    # The ordinary Flask application has no process shutdown endpoint.
    from ovgme_builder.desktop_server import DesktopLifecycle

    lifecycle = current_app.extensions.get("ovgme_desktop_lifecycle")
    if not isinstance(lifecycle, DesktopLifecycle):
        abort(404)
    _confirm("Confirm exit before continuing.")
    if not lifecycle.request_close(from_request=True):
        raise RevisionConflict("An operation is still running. Wait for it or cancel safely.")
    return render_template("desktop_exit.html")


@bp.get("/health")
def health() -> Response:
    return jsonify(status="ok")


@bp.post("/projects")
def create() -> Response:
    metadata, destination = _metadata(), _destination()
    with _claim_submission():
        project = _projects().create(metadata, destination=destination)
    return _creation_response(project.id, "Project created.")


@bp.get("/templates")
def template_library() -> str:
    offset = request.args.get("offset", 0, type=int)
    page = _projects().templates(offset)
    return render_template("templates.html", page=page, offset=offset)


@bp.get("/templates/new")
def template_new() -> str:
    return render_template("template_new.html", label_limit=TEMPLATE_LABEL_LIMIT)


@bp.post("/templates")
def template_create() -> Response:
    folders = tuple(
        line for line in request.form.get("folders", "").replace("\r\n", "\n").split("\n") if line
    )
    with _claim_submission():
        template = _projects().create_template(request.form.get("label", ""), _metadata(), folders)
    flash("Template saved.", "success")
    return _mutation_response(url_for("web.template_detail", template_id=template.id))


@bp.get("/projects/<uuid:project_id>/history/<int:revision>/template")
def template_save_page(project_id: UUID, revision: int) -> str:
    source, folders = _projects().template_source(project_id, revision)
    return render_template(
        "template_save.html", source=source, folders=folders, label_limit=TEMPLATE_LABEL_LIMIT
    )


@bp.post("/projects/<uuid:project_id>/history/<int:revision>/template")
def template_save(project_id: UUID, revision: int) -> Response:
    with _claim_submission():
        template = _projects().save_template(
            project_id,
            revision,
            request.form.get("label", ""),
            include_folders=request.form.get("include_folders") == "yes",
        )
    flash("Template saved. Source project unchanged.", "success")
    return _mutation_response(url_for("web.template_detail", template_id=template.id))


@bp.get("/templates/<uuid:template_id>")
def template_detail(template_id: UUID) -> str:
    return render_template("template_detail.html", template=_projects().template(template_id))


@bp.post("/templates/<uuid:template_id>/instantiate")
def template_instantiate(template_id: UUID) -> Response:
    metadata, destination = _metadata(), _destination()
    with _claim_submission():
        project = _projects().instantiate_template(template_id, metadata, destination=destination)
    return _creation_response(project.id, "Project created from template.")


@bp.post("/templates/<uuid:template_id>/delete")
def template_delete(template_id: UUID) -> Response:
    _confirm("Confirm deletion of this template")
    _projects().delete_template(template_id)
    flash("Template deleted. Existing projects unchanged.", "success")
    return _mutation_response(url_for("web.template_library"))


@bp.get("/projects/<uuid:project_id>")
def editor(project_id: UUID) -> str:
    view = _projects().view(project_id)
    return render_template(
        "editor.html",
        view=view,
        project=view.project,
        deployment=_deployments().list().get(project_id),
        entries=[asdict(entry) for entry in view.entries],
        file_count=sum(not entry.directory for entry in view.entries),
        total_bytes=sum(entry.size for entry in view.entries),
    )


@bp.get("/projects/<uuid:project_id>/layout")
def project_layout(project_id: UUID) -> str:
    view = _projects().view(project_id)
    return render_template(
        "project_layout.html",
        project=view.project,
        schema=view.schema,
        schemas=_schemas().list(),
        deployment=_deployments().list().get(project_id),
        preview=None,
        review_token="",
    )


def _selected_layout_schema() -> PackageSchema:
    schema = _repair_schema()
    if schema is None:
        raise PackageError("Select a layout schema")
    return schema


def _layout_signer() -> TimestampSigner:
    secret = current_app.secret_key
    assert secret is not None
    return TimestampSigner(secret, salt="project-layout-review")


@bp.post("/projects/<uuid:project_id>/layout/preview")
def project_layout_preview(project_id: UUID) -> str:
    schema, rules = _selected_layout_schema(), _repair_rules()
    project, preview = _projects().layout_preview(project_id, _revision(), schema, rules)
    review_token = ""
    if preview.plan is not None or preview.draft:
        review_token = _layout_signer().sign(layout_review_key(project, preview)).decode("ascii")
    return render_template(
        "project_layout.html",
        project=project,
        schema=schema,
        schemas=_schemas().list(),
        deployment=_deployments().list().get(project_id),
        preview=preview,
        review_token=review_token,
    )


@bp.post("/projects/<uuid:project_id>/layout/apply")
def project_layout_apply(project_id: UUID) -> Response:
    _confirm("Confirm the reviewed package layout")
    try:
        expected = (
            _layout_signer()
            .unsign(request.form.get("review_token", ""), max_age=3600)
            .decode("ascii")
        )
    except (BadSignature, UnicodeError) as error:
        raise RevisionConflict("Layout review expired or invalid; preview again") from error
    updated = _projects().apply_layout(
        project_id, _revision(), _selected_layout_schema(), _repair_rules(), expected
    )
    deployment = _deployments().list().get(project_id)
    message = (
        f"Migrated layout saved as revision {updated.revision}. "
        f"Active deployment (revision {deployment.revision}) was not modified; "
        "remove it before deploying the new revision."
        if deployment is not None
        else "Layout saved as a new revision. Nothing was deployed."
    )
    return _creation_response(project_id, message)


def _merges() -> MergeSessions:
    return cast(MergeSessions, current_app.extensions["ovgme_merge_sessions"])


@bp.get("/projects/<uuid:project_id>/merge")
def merge(project_id: UUID) -> str:
    return render_template("merge.html", project=_projects().get(project_id), key=uuid4().hex)


def _update_uploads() -> tuple[UploadFile, ...]:
    files = request.files.getlist("files")
    paths = request.form.getlist("paths")
    if len(files) != len(paths) or any(not file.filename for file in files):
        raise PackageError("Every uploaded file must have one relative path.")
    return tuple(
        UploadFile(path, file.stream, _stream_size(file.stream))
        for path, file in zip(paths, files, strict=True)
    )


@bp.post("/projects/<uuid:project_id>/merge/<key>/stage")
def merge_stage(project_id: UUID, key: str) -> Response:
    revision = _revision()
    uploads = _update_uploads()
    folders = request.form.getlist("folders")
    with _merges().start(_csrf_token(), project_id, revision, key) as stage:
        if request.form.get("mode") == "zip":
            if len(uploads) != 1 or folders:
                raise PackageError("Select exactly one ZIP archive")
            stage_zip(stage.root, uploads[0], _limits(), stage)
        else:
            stage_files(stage.root, uploads, folders, _limits(), stage)
        stage.entries = tuple(sorted(scan_payload(stage.root, _limits()), key=lambda e: e.path))
    return _mutation_response(url_for("web.merge_mapping", project_id=project_id, key=key))


@bp.get("/projects/<uuid:project_id>/merge/<key>/map")
def merge_mapping(project_id: UUID, key: str) -> str:
    stage = _merges().inspect(_csrf_token(), project_id, key)
    project = _projects().get(project_id)
    if project.revision != stage.revision:
        raise RevisionConflict("Project changed; start a new merge review")
    return render_template(
        "merge_mapping.html",
        project=project,
        key=key,
        entries=stage.entries,
        schema=_projects().schema(project_id),
    )


@bp.post("/projects/<uuid:project_id>/merge/<key>/map")
def merge_map(project_id: UUID, key: str) -> Response:
    with _merges().mapping(_csrf_token(), project_id, key) as stage:
        stage.phase("Comparing package files")
        mapped = _projects().map_update(
            project_id,
            stage.revision,
            stage.entries,
            request.form.get("source", ""),
            request.form.get("destination", ""),
        )
        stage.preview = _projects().merge_preview(
            project_id,
            stage.revision,
            mapped,
            lambda entry: hash_file(stage.root / entry.path, stage, expected_size=entry.size),
            _limits().max_entries,
            stage,
        )
    return _mutation_response(url_for("web.merge_review", project_id=project_id, key=key))


@bp.get("/projects/<uuid:project_id>/merge/<key>")
def merge_review(project_id: UUID, key: str) -> str:
    revision, preview, preview_key = _merges().review(_csrf_token(), project_id, key)
    project = _projects().get(project_id)
    if project.revision != revision:
        raise RevisionConflict("Project changed; start a new merge review")
    return render_template(
        "merge_review.html",
        project=project,
        key=key,
        preview=preview,
        removable={entry.path for entry in preview.current if not entry.directory},
        preview_key=preview_key,
    )


@bp.post("/projects/<uuid:project_id>/merge/<key>/apply")
def merge_apply(project_id: UUID, key: str) -> Response:
    _confirm("Confirm the update before publishing a new revision.")
    with _merges().apply(
        _csrf_token(), project_id, key, request.form.get("preview_key", "")
    ) as stage:
        assert stage.preview is not None
        selected = stage.preview.select(
            request.form.getlist("replace"), request.form.getlist("remove")
        )
        project = _projects().get(project_id)
        if project.revision != stage.revision:
            raise RevisionConflict("Project changed; start a new merge review")
        version = request.form.get("version", "")
        metadata = replace(project.metadata, version=version or None)
        _limits().check_plan(
            PackagePlan(
                metadata,
                tuple(
                    PayloadEntry(path, entry.directory, entry.size)
                    for path, (entry, _) in selected.items()
                ),
            )
        )
        _projects().merge_update(project_id, stage.revision, stage.root, selected, version, stage)
    return _creation_response(project_id, "Update merged as a new revision. Nothing was deployed.")


@bp.get("/projects/<uuid:project_id>/merge/<key>/status")
def merge_status(project_id: UUID, key: str) -> Response:
    return jsonify(_merges().status(_csrf_token(), project_id, key))


@bp.post("/projects/<uuid:project_id>/merge/<key>/cancel")
def merge_cancel(project_id: UUID, key: str) -> Response:
    _merges().cancel(_csrf_token(), project_id, key)
    return _mutation_response(url_for("web.merge", project_id=project_id))


_REPAIR_ID = UUID(int=0)


def _repairs() -> RepairSessions:
    return cast(RepairSessions, current_app.extensions["ovgme_repair_sessions"])


@bp.get("/repair")
def repair() -> str:
    return render_template("repair.html", key=uuid4().hex)


@bp.post("/repair/<key>/stage")
def repair_stage(key: str) -> Response:
    archive = request.files.get("archive")
    if archive is None or not archive.filename:
        raise PackageError("Select a ZIP archive")
    upload = UploadFile(archive.filename, archive.stream, _stream_size(archive.stream))
    with _repairs().start(_csrf_token(), _REPAIR_ID, 0, key) as stage:
        stage.details = inspect_repair(stage.root, upload, _limits(), stage)
        stage.entries = tuple(sorted(scan_payload(stage.root, _limits()), key=lambda e: e.path))
    return _mutation_response(url_for("web.repair_mapping", key=key))


@bp.get("/repair/<key>/map")
def repair_mapping(key: str) -> str:
    stage = _repairs().inspect(_csrf_token(), _REPAIR_ID, key)
    assert stage.details is not None
    diagnosis = stage.details
    previous = stage.preview
    metadata = previous.metadata if previous else diagnosis.canonical
    if metadata is None:
        try:
            metadata = PackageMetadata(Path(diagnosis.filename).stem, TargetProfile.GENERIC)
        except PackageError:
            pass  # User must enter a valid package name.
    return render_template(
        "repair_mapping.html",
        key=key,
        diagnosis=diagnosis,
        entries=stage.entries,
        metadata=metadata,
        candidates=metadata_candidates(stage.entries),
        previous=previous,
        schemas=_schemas().list(),
    )


def _repair_schema() -> PackageSchema | None:
    selected = request.form.get("schema", "")
    if not selected:
        return None
    try:
        schema_id, version = selected.split(":")
        return _schemas().get(schema_id, int(version))
    except ValueError as error:
        # PackageError is a ValueError; retain catalog diagnostics.
        if isinstance(error, PackageError):
            raise
        raise PackageError("Select a valid schema version") from error


def _repair_rules() -> tuple[RootMapping, ...]:
    lines = [line for line in request.form.get("layout_rules", "").splitlines() if line.strip()]
    _limits().check_count(len(lines))
    rules = []
    for line in lines:
        source, separator, destination = line.partition(" => ")
        if not separator or not source or not destination:
            raise PackageError("Use one mapping per line: source => destination ( / means root)")
        rules.append(
            RootMapping("" if source == "/" else source, "" if destination == "/" else destination)
        )
    return tuple(rules)


@bp.post("/repair/<key>/map")
def repair_map(key: str) -> Response:
    source = request.form.get("source")
    if not source:
        raise PackageError("Choose the archive root explicitly")
    with _repairs().mapping(_csrf_token(), _REPAIR_ID, key) as stage:
        stage.phase("Preparing repaired package preview")
        assert stage.details is not None
        schema = _repair_schema()
        stage.preview = plan_repair(
            stage.entries,
            "" if source == "/" else source,
            request.form.getlist("exclude"),
            _metadata(),
            _limits(),
            _destination(),
            schema=schema,
            rules=_repair_rules(),
            filename=stage.details.filename,
            source_digest=stage.details.archive_sha256,
        )
        if schema is not None and stage.preview.plan is not None:
            stage.preview = replace(
                stage.preview, payload_digest=payload_fingerprint(stage.root, stage.entries, stage)
            )
    return _mutation_response(url_for("web.repair_review", key=key))


@bp.get("/repair/<key>")
def repair_review(key: str) -> str:
    _, preview, preview_key = _repairs().review(_csrf_token(), _REPAIR_ID, key)
    return render_template("repair_review.html", key=key, preview=preview, preview_key=preview_key)


@bp.post("/repair/<key>/apply")
def repair_apply(key: str) -> Response:
    _confirm("Confirm creation of a new repaired project")
    with _repairs().apply(
        _csrf_token(), _REPAIR_ID, key, request.form.get("preview_key", "")
    ) as stage:
        assert stage.preview is not None
        stage.preview.require_plan()
        actual = tuple(sorted(scan_payload(stage.root, _limits()), key=lambda entry: entry.path))
        if actual != stage.entries:
            raise PackageError("Staged archive contents changed; start a new review")
        if stage.preview.payload_digest and (
            payload_fingerprint(stage.root, actual, stage) != stage.preview.payload_digest
        ):
            raise PackageError("Staged archive bytes changed; start a new review")
        project = _projects().repair_package(
            stage.root, stage.preview, stage, destination=stage.preview.destination
        )
    return _creation_response(project.id, "Repaired package created. Original ZIP unchanged.")


@bp.get("/repair/<key>/status")
def repair_status(key: str) -> Response:
    return jsonify(_repairs().status(_csrf_token(), _REPAIR_ID, key))


@bp.post("/repair/<key>/cancel")
def repair_cancel(key: str) -> Response:
    _repairs().cancel(_csrf_token(), _REPAIR_ID, key)
    return _mutation_response(url_for("web.repair"))


@bp.get("/projects/<uuid:project_id>/history")
def history(project_id: UUID) -> str:
    offset = request.args.get("offset", 0, type=int)
    result = _projects().history(project_id, offset)
    return render_template("history.html", history=result, project=result.current, offset=offset)


@bp.get("/projects/<uuid:project_id>/history/<int:revision>")
def review_revision(project_id: UUID, revision: int) -> str:
    result = _projects().compare_revision(project_id, revision)
    offset = request.args.get("offset", 0, type=int)
    if not 0 <= offset <= 1_000_000:
        raise PackageError("Invalid comparison page")
    return render_template(
        "revision_review.html",
        project=result.current,
        selected=result.selected,
        rows=result.rows[offset : offset + 200],
        counts=Counter(row.change.value for row in result.rows),
        total=len(result.rows),
        offset=offset,
    )


@bp.post("/projects/<uuid:project_id>/history/<int:revision>/restore")
def restore_revision(project_id: UUID, revision: int) -> Response:
    _confirm("Confirm revision restoration before continuing.")
    if _jobs().active() is not None:
        raise RevisionConflict("A mod operation is already running. Return to Projects.")
    _projects().restore_revision(project_id, _revision(), revision)
    return _editor_redirect(project_id, f"Revision {revision} restored as a new project revision.")


@bp.post("/projects/<uuid:project_id>/metadata")
def metadata(project_id: UUID) -> Response:
    _projects().update(project_id, _revision(), _metadata(), destination=_destination())
    return _editor_redirect(project_id, "Package properties saved.")


@bp.post("/projects/<uuid:project_id>/duplicate")
def duplicate(project_id: UUID) -> Response:
    revision = _revision()
    with _claim_submission():
        project = _projects().duplicate(project_id, revision)
    return _creation_response(project.id, "Independent project copy created.")


@bp.post("/projects/<uuid:project_id>/delete")
def delete(project_id: UUID) -> Response:
    _confirm()
    _projects().delete(project_id, _revision())
    flash("Project deleted.", "success")
    return cast(Response, redirect(url_for("web.home"), code=303))


@bp.post("/projects/<uuid:project_id>/files")
def upload(project_id: UUID) -> Response:
    uploads = _update_uploads()
    folders = request.form.getlist("folders")
    _limits().check_count(len(uploads) + len(folders))
    _projects().add_files(project_id, _revision(), uploads, folders)
    return jsonify(url=url_for("web.editor", project_id=project_id))


@bp.post("/projects/<uuid:project_id>/folders")
def folder(project_id: UUID) -> Response:
    _projects().create_folder(project_id, _revision(), request.form.get("path", ""))
    return _editor_redirect(project_id, "Folder created.")


@bp.post("/projects/<uuid:project_id>/rename")
def rename(project_id: UUID) -> Response:
    _projects().rename_entry(
        project_id, _revision(), request.form.get("path", ""), request.form.get("name", "")
    )
    return _editor_redirect(project_id, "Item renamed.")


@bp.post("/projects/<uuid:project_id>/remove")
def remove(project_id: UUID) -> Response:
    _confirm()
    _projects().delete_entry(project_id, _revision(), request.form.get("path", ""))
    return _editor_redirect(project_id, "Item deleted.")


@bp.post("/import")
def import_package() -> Response:
    target = _target()
    destination = _destination()
    archive = request.files.get("archive")
    if archive is None or not archive.filename:
        raise PackageError("Select an OvGME ZIP archive.")
    validate_component(archive.filename)
    size = _stream_size(archive.stream)
    _limits().check_archive(size)
    with _claim_submission(), TemporaryDirectory(prefix="ovgme-upload-") as temporary:
        staged = Path(temporary) / archive.filename
        with staged.open("xb") as sink:
            copy_exact(archive.stream, sink, size)
        project = _projects().import_archive(staged, target, destination=destination)
    if Path(archive.filename).stem != project.metadata.name:
        flash(
            f"Imported using the internal mod folder: {project.metadata.name}. "
            "Rebuilt ZIPs will use this name.",
            "info",
        )
    return _creation_response(project.id, "Package imported as a new project.")


@bp.post("/projects/<uuid:project_id>/export")
def export(project_id: UUID) -> Response:
    temporary = TemporaryDirectory(prefix="ovgme-download-")
    try:
        path = _projects().export(project_id, _revision(), Path(temporary.name))
        response = send_file(path, as_attachment=True, download_name=path.name, conditional=False)
    except BaseException:
        temporary.cleanup()
        raise
    # A normal WSGI ClosingIterator closes the file before deleting its directory.
    # Keep the iterable streaming; do not materialize the archive in memory.
    response.direct_passthrough = False
    response.call_on_close(temporary.cleanup)
    return response


def _batches() -> BatchJobs:
    return cast(BatchJobs, current_app.extensions["ovgme_batch_jobs"])


@bp.get("/batch")
def batch_workspace() -> ResponseReturnValue:
    existing = _batches().current(_csrf_token())
    if existing is not None:
        return redirect(url_for("web.batch_detail", batch_id=existing.id))
    return render_template("batch.html", projects=_projects().list(), limit=MAX_BATCH_ITEMS)


@bp.post("/batch/preview")
def batch_preview() -> ResponseReturnValue:
    preview = _batches().preview(
        _csrf_token(), request.form.get("operation", ""), request.form.getlist("projects")
    )
    return redirect(url_for("web.batch_detail", batch_id=preview.id), 303)


@bp.get("/batch/<uuid:batch_id>")
def batch_detail(batch_id: UUID) -> str:
    return render_template("batch_detail.html", batch=_batches().status(_csrf_token(), batch_id))


@bp.post("/batch/<uuid:batch_id>/start")
def batch_start(batch_id: UUID) -> ResponseReturnValue:
    _confirm("Confirm the reviewed batch before continuing.")
    _batches().start(_csrf_token(), batch_id)
    return redirect(url_for("web.batch_detail", batch_id=batch_id), 303)


@bp.get("/batch/<uuid:batch_id>/status")
def batch_status(batch_id: UUID) -> Response:
    batch = _batches().status(_csrf_token(), batch_id)
    return jsonify(
        state=batch.state,
        finished=batch.finished,
        total=len(batch.items),
        items=[item.status for item in batch.items],
    )


@bp.post("/batch/<uuid:batch_id>/cancel")
def batch_cancel(batch_id: UUID) -> ResponseReturnValue:
    _batches().cancel(_csrf_token(), batch_id)
    return redirect(url_for("web.batch_detail", batch_id=batch_id), 303)


@bp.post("/batch/<uuid:batch_id>/discard")
def batch_discard(batch_id: UUID) -> ResponseReturnValue:
    _confirm("Confirm discarding this batch and its staged ZIPs.")
    _batches().discard(_csrf_token(), batch_id)
    return redirect(url_for("web.batch_workspace"), 303)


@bp.get("/batch/<uuid:batch_id>/download/<uuid:project_id>")
def batch_download(batch_id: UUID, project_id: UUID) -> Response:
    jobs = _batches()
    owner = _csrf_token()
    path = jobs.acquire_download(owner, batch_id, project_id)
    try:
        response = send_file(path, as_attachment=True, download_name=path.name, conditional=False)
    except BaseException:
        jobs.release_download(owner, batch_id)
        raise
    response.direct_passthrough = False
    response.call_on_close(lambda: jobs.release_download(owner, batch_id))
    return response


def _schemas() -> SchemaCatalog:
    return cast(SchemaCatalog, current_app.extensions["ovgme_schemas"])


def _schema_fields(schema_id: str, version: int = 1) -> PackageSchema:
    return PackageSchema(
        schema_id,
        version,
        request.form.get("label", ""),
        _target(),
        request.form.get("prefix", ""),
    )


def _schema_saved(schema: PackageSchema) -> Response:
    flash(f"Schema saved: {schema.label}, version {schema.version}.", "success")
    return _mutation_response(url_for("web.schema_manager"))


@bp.get("/schemas")
def schema_manager() -> str:
    schemas = _schemas().list()
    latest = {schema.id: schema.version for schema in schemas}
    return render_template("schemas.html", schemas=schemas, latest=latest)


@bp.get("/schemas/new")
def schema_new() -> str:
    return render_template(
        "schema_form.html", mode="new", source=None, action=url_for("web.schema_create")
    )


@bp.post("/schemas")
def schema_create() -> Response:
    with _claim_submission():
        schema = _schemas().create(_schema_fields(request.form.get("schema_id", "")))
    return _schema_saved(schema)


@bp.get("/schemas/<schema_id>/<int:version>/edit")
def schema_edit_page(schema_id: str, version: int) -> str:
    source = _schemas().get(schema_id, version)
    if source.builtin:
        raise PackageError("Built-in schemas are read-only; create a custom copy")
    return render_template(
        "schema_form.html",
        mode="edit",
        source=source,
        action=url_for("web.schema_edit", schema_id=schema_id, version=version),
    )


@bp.post("/schemas/<schema_id>/<int:version>/edit")
def schema_edit(schema_id: str, version: int) -> Response:
    with _claim_submission():
        schema = _schemas().edit(_schema_fields(schema_id, version))
    return _schema_saved(schema)


@bp.get("/schemas/<schema_id>/<int:version>/duplicate")
def schema_duplicate_page(schema_id: str, version: int) -> str:
    source = _schemas().get(schema_id, version)
    return render_template(
        "schema_form.html",
        mode="duplicate",
        source=source,
        action=url_for("web.schema_duplicate", schema_id=schema_id, version=version),
    )


@bp.post("/schemas/<schema_id>/<int:version>/duplicate")
def schema_duplicate(schema_id: str, version: int) -> Response:
    with _claim_submission():
        schema = _schemas().duplicate(
            schema_id, version, _schema_fields(request.form.get("schema_id", ""))
        )
    return _schema_saved(schema)


@bp.get("/schemas/<schema_id>/<int:version>/delete")
def schema_delete_page(schema_id: str, version: int) -> str:
    source = _schemas().get(schema_id, version)
    if source.builtin:
        raise PackageError("Built-in schemas cannot be deleted")
    return render_template("schema_delete.html", source=source)


@bp.post("/schemas/<schema_id>/<int:version>/delete")
def schema_delete(schema_id: str, version: int) -> Response:
    _confirm("Confirm deleting this schema version.")
    _schemas().delete(schema_id, version)
    flash("Schema version deleted. Project files and other versions are unchanged.", "success")
    return _mutation_response(url_for("web.schema_manager"))
