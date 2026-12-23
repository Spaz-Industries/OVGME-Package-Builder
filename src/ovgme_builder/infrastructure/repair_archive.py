"""Inspect a fully CRC-checked private ZIP stage using the strict importer."""

from pathlib import Path

from ovgme_builder.domain.deployment_progress import DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError, validate_component
from ovgme_builder.domain.repair import RepairDiagnosis
from ovgme_builder.domain.upload import UploadFile
from ovgme_builder.infrastructure.update_source import stage_zip
from ovgme_builder.infrastructure.zip_format import archive_stem, inspect_archive, open_checked_zip


def inspect_repair(
    root: Path, upload: UploadFile, limits: ArchiveLimits, progress: DeploymentProgress
) -> RepairDiagnosis:
    validate_component(upload.path)
    stem = archive_stem(Path(upload.path))
    # Every member (including ignored source files) must pass safety, size and CRC checks
    # before any failure can be treated as a repairable layout/metadata issue.
    stage_zip(root, upload, limits, progress, keep_archive=True)
    archive_path = root.parent / "source.zip"
    progress.phase("Diagnosing package layout")
    with open_checked_zip(archive_path, limits) as archive:
        try:
            inspected = inspect_archive(archive, stem, TargetProfile.GENERIC, limits)
            limits.check_plan(inspected.plan)
            diagnosis = RepairDiagnosis(upload.path, inspected.plan.metadata, None)
        except PackageError as error:
            diagnosis = RepairDiagnosis(upload.path, None, str(error))
    archive_path.unlink()
    progress.checkpoint()
    return diagnosis
