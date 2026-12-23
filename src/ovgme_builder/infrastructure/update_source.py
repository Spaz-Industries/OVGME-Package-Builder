"""Safely stage ordinary ZIPs and file batches without package metadata assumptions."""

from collections.abc import Sequence
from pathlib import Path

from ovgme_builder.domain.deployment_progress import DeploymentProgress
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.paths import PackageError, PathIndex, path_parts
from ovgme_builder.domain.upload import UploadFile
from ovgme_builder.infrastructure.filesystem import iter_exact
from ovgme_builder.infrastructure.zip_format import open_checked_zip, validated_members


def copy_update(upload: UploadFile, target: Path, progress: DeploymentProgress) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    progress.file(upload.path)
    with target.open("xb") as writer:
        for chunk in iter_exact(upload.stream, upload.size):
            progress.checkpoint()
            writer.write(chunk)
            progress.advance(len(chunk))


def stage_files(
    root: Path,
    uploads: Sequence[UploadFile],
    folders: Sequence[str],
    limits: ArchiveLimits,
    progress: DeploymentProgress,
) -> None:
    index = PathIndex(limits.max_entries)
    if not uploads and not folders:
        raise PackageError("Select update files or folders")
    for folder in folders:
        index.add(folder, True)
    total = 0
    for upload in uploads:
        index.add(upload.path, False)
        limits.check_entry(upload.size, upload.size)
        total += upload.size
        limits.check_total(total)
    progress.phase("Staging update files", total)
    for folder in folders:
        progress.checkpoint()
        root.joinpath(*path_parts(folder)).mkdir(parents=True, exist_ok=True)
    for upload in uploads:
        copy_update(upload, root.joinpath(*path_parts(upload.path)), progress)


def stage_zip(
    root: Path,
    upload: UploadFile,
    limits: ArchiveLimits,
    progress: DeploymentProgress,
    *,
    keep_archive: bool = False,
) -> None:
    limits.check_archive(upload.size)
    archive_path = root.parent / "source.zip"
    progress.phase("Staging ZIP", upload.size)
    copy_update(upload, archive_path, progress)
    with open_checked_zip(archive_path, limits) as archive:
        members = validated_members(archive, limits)
        progress.phase("Extracting update", sum(m.info.file_size for m in members))
        for member in members:
            progress.checkpoint()
            target = root.joinpath(*path_parts(member.path))
            if member.directory:
                target.mkdir(parents=True, exist_ok=True)
            else:
                with archive.open(member.info) as reader:
                    copy_update(
                        UploadFile(member.path, reader, member.info.file_size), target, progress
                    )
    if not keep_archive:
        archive_path.unlink()
