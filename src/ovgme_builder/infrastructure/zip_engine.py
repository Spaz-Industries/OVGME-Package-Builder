"""Streaming ZIP adapter for controlled, exclusively owned project storage."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, LargeZipFile, ZipFile

from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import PackageMetadata, PackagePlan, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.infrastructure.filesystem import (
    LimitedArchiveFile,
    copy_exact,
    require_directory,
    require_new,
    safe_stat,
    scan_payload,
)
from ovgme_builder.infrastructure.zip_format import (
    SUPPORTED_COMPRESSION,
    InspectedArchive,
    archive_stem,
    inspect_archive,
    open_checked_zip,
)


class ZipPackageEngine:
    """Generate and import canonical archives; callers provide controlled directories."""

    def __init__(
        self, limits: ArchiveLimits | None = None, *, compression: int = ZIP_STORED
    ) -> None:
        if compression not in SUPPORTED_COMPRESSION:
            raise PackageError("Use ZIP_STORED or ZIP_DEFLATED compression")
        self.limits = limits or ArchiveLimits()
        self.compression = compression

    def preview(self, root: Path, metadata: PackageMetadata) -> PackagePlan:
        try:
            plan = PackagePlan(metadata, tuple(scan_payload(root, self.limits)))
            self.limits.check_plan(plan)
            return plan
        except OSError as error:
            raise PackageError(f"Cannot inspect payload: {error}") from error

    def export(self, root: Path, metadata: PackageMetadata, output_dir: Path) -> Path:
        """Stage and verify a complete ZIP; publish atomically without overwriting."""
        try:
            require_directory(output_dir)
            if output_dir.resolve().is_relative_to(root.resolve()):
                raise PackageError("Output directory cannot be inside the payload")
            destination = output_dir / metadata.filename
            require_new(destination)
            plan = self.preview(root, metadata)
            with TemporaryDirectory(prefix=".ovgme-build-", dir=output_dir) as temporary:
                staged = Path(temporary) / metadata.filename
                self._write_zip(staged, root, plan)
                self._verify_zip(staged, metadata.target, plan)
                # A hard link atomically publishes the completed file without clobbering.
                # The staged name is removed by TemporaryDirectory, leaving one link.
                os.link(staged, destination)
            return destination
        except (OSError, LargeZipFile) as error:
            raise PackageError(f"Cannot build ZIP archive: {error}") from error

    def _write_zip(self, destination: Path, root: Path, plan: PackagePlan) -> None:
        stem = plan.metadata.name
        with (
            LimitedArchiveFile(destination, self.limits) as staged,
            ZipFile(staged, "w", compression=self.compression, allowZip64=False) as archive,
        ):
            archive.writestr(f"{stem}/", b"")
            for name, data in plan.metadata.metadata_files().items():
                archive.writestr(name, data)
            for entry in plan.entries:
                source_path = root.joinpath(*entry.path.split("/"))
                directory, size = safe_stat(source_path)
                if directory != entry.directory or size != entry.size:
                    raise PackageError(f"Payload changed while building: {entry.path!r}")
                name = f"{stem}/{entry.path}"
                if directory:
                    archive.writestr(f"{name}/", b"")
                else:
                    with source_path.open("rb") as source, archive.open(name, "w") as sink:
                        copy_exact(source, sink, entry.size)

    def _verify_zip(self, path: Path, target: TargetProfile, plan: PackagePlan) -> None:
        with open_checked_zip(path, self.limits) as archive:
            inspected = inspect_archive(archive, archive_stem(path), target, self.limits)
            if (
                tuple(archive.namelist()) != plan.archive_names
                or inspected.plan.entries != plan.entries
            ):
                raise PackageError("Generated archive does not match preview")
            with open(os.devnull, "wb") as discard:
                for entry, info in inspected.payload:
                    if not entry.directory:
                        with archive.open(info) as source:
                            copy_exact(source, discard, entry.size)

    def import_archive(self, path: Path, target: TargetProfile, destination: Path) -> PackagePlan:
        """Validate, extract to a private sibling staging tree, then rename it into place."""
        try:
            require_directory(destination.parent)
            require_new(destination)
            stem = archive_stem(path)
            with open_checked_zip(path, self.limits) as archive:
                inspected = inspect_archive(archive, stem, target, self.limits)
                with TemporaryDirectory(
                    prefix=".ovgme-import-", dir=destination.parent
                ) as temporary:
                    staged = Path(temporary) / "payload"
                    staged.mkdir()
                    self._extract(archive, inspected, staged)
                    require_new(destination)
                    # The caller owns this parent exclusively; Phase 2 will add project locking.
                    staged.rename(destination)
            return inspected.plan
        except OSError as error:
            raise PackageError(f"Cannot import ZIP archive: {error}") from error

    @staticmethod
    def _extract(archive: ZipFile, inspected: InspectedArchive, root: Path) -> None:
        for entry, info in inspected.payload:
            path = root.joinpath(*entry.path.split("/"))
            if entry.directory:
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, path.open("xb") as sink:
                    copy_exact(source, sink, entry.size)
