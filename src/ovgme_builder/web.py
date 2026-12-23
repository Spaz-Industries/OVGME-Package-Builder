"""Local HTTP adapter; package and project rules remain in application services."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from hmac import compare_digest
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from typing import IO, cast
from uuid import UUID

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
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from ovgme_builder.app_version import application_version
from ovgme_builder.application.deployment_jobs import DeploymentJobs, JobSnapshot
from ovgme_builder.application.deployments import DeploymentService
from ovgme_builder.application.form_submissions import FormSubmissions, Submission
from ovgme_builder.application.legacy_archives import LegacyArchives
from ovgme_builder.application.projects import ProjectService
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.paths import PackageError, validate_component
from ovgme_builder.domain.project import (
    DESTINATION_NAME_LIMIT,
    DESTINATION_ROOT_LIMIT,
    DestinationDetails,
    ProjectNotFound,
    RevisionConflict,
)
from ovgme_builder.domain.upload import UploadFile
from ovgme_builder.infrastructure.filesystem import copy_exact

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
    if isinstance(error, ProjectNotFound):
        return _error(str(error), 404)
    if isinstance(error, RevisionConflict):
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


@bp.post("/projects/<uuid:project_id>/undeploy")
def undeploy(project_id: UUID) -> ResponseReturnValue:
    _confirm("Confirm removal before continuing.")
    try:
        identity = UUID(request.form.get("deployment_id", ""))
    except ValueError as error:
        raise PackageError("Reload the dashboard before removing a deployment.") from error
    if request.accept_mimetypes.best == "application/json":
        return _job_response(_jobs().start_removal(project_id, identity))
    if _jobs().active() is not None:
        raise RevisionConflict("A mod operation is already running. Return to Projects.")
    _deployments().remove(project_id, identity)
    flash("Mod removed and original files restored.", "success")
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


@bp.get("/projects/<uuid:project_id>")
def editor(project_id: UUID) -> str:
    view = _projects().view(project_id)
    return render_template(
        "editor.html",
        view=view,
        project=view.project,
        entries=[asdict(entry) for entry in view.entries],
        file_count=sum(not entry.directory for entry in view.entries),
        total_bytes=sum(entry.size for entry in view.entries),
    )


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
    files = request.files.getlist("files")
    paths = request.form.getlist("paths")
    folders = request.form.getlist("folders")
    if len(files) != len(paths) or any(not file.filename for file in files):
        raise PackageError("Every uploaded file must have one relative path.")
    _limits().check_count(len(files) + len(folders))
    uploads = tuple(
        UploadFile(path, file.stream, _stream_size(file.stream))
        for path, file in zip(paths, files, strict=True)
    )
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
