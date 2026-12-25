"""Inspect a fully CRC-checked private ZIP stage using the strict importer."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

from ovgme_builder.domain.deployment_progress import DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PayloadEntry, TargetProfile
from ovgme_builder.domain.paths import PackageError, path_parts, validate_component
from ovgme_builder.domain.repair import RepairDiagnosis
from ovgme_builder.domain.upload import UploadFile
from ovgme_builder.infrastructure.filesystem import hash_file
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
    progress.phase("Fingerprinting source archive")
    diagnosis = replace(diagnosis, archive_sha256=hash_file(archive_path, progress))
    archive_path.unlink()
    progress.checkpoint()
    return diagnosis


def payload_fingerprint(
    root: Path, entries: tuple[PayloadEntry, ...], progress: DeploymentProgress
) -> str:
    """Bind a schema review to the exact staged bytes, using bounded streaming reads."""
    digest = hashlib.sha256()
    progress.phase("Verifying staged payload", len(entries), unit="entries")
    for entry in entries:
        progress.checkpoint()
        content = (
            None
            if entry.directory
            else hash_file(
                root.joinpath(*path_parts(entry.path)), progress, expected_size=entry.size
            )
        )
        digest.update(
            json.dumps((entry.path, entry.directory, entry.size, content)).encode("ascii")
        )
        progress.advance(1)
    return digest.hexdigest()
