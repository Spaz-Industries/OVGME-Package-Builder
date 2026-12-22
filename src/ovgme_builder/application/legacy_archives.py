"""Browse and import explicitly selected archives without modifying their library."""

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from ovgme_builder.application.projects import ProjectService
from ovgme_builder.application.workspace import ARCHIVE_DIRECTORY, WorkspaceRepository
from ovgme_builder.domain.limits import ArchiveLimits
from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError, validate_component
from ovgme_builder.domain.project import DestinationDetails, Project, RevisionConflict
from ovgme_builder.infrastructure.directory_browser import FolderListing, browse_folder
from ovgme_builder.infrastructure.filesystem import copy_exact, safe_stat
from ovgme_builder.infrastructure.local_paths import directory, separate


@dataclass(frozen=True)
class LegacyArchive:
    name: str
    size: int


class LegacyArchives:
    def __init__(
        self,
        repository: WorkspaceRepository,
        projects: ProjectService,
        private: Path,
        limits: ArchiveLimits,
    ) -> None:
        self._repository = repository
        self._projects = projects
        self._private = private
        self._limits = limits

    def configured(self) -> str:
        with self._repository.transaction() as records:
            return records.setting(ARCHIVE_DIRECTORY)

    def browse(self, value: str) -> FolderListing:
        with self._repository.transaction() as records:
            protected = (self._private, *(Path(item.root) for item in records.list_deployments()))
        return browse_folder(value, protected)

    def configure(self, value: str) -> None:
        with self._repository.transaction() as records:
            if value:
                root = directory(value)
                separate(root, self._private)
                for deployment in records.list_deployments():
                    separate(root, Path(deployment.root))
                value = str(root)
            records.set_setting(ARCHIVE_DIRECTORY, value)

    def _selected_root(self, expected: str | None) -> str:
        value = self.configured()
        if expected is not None and value != expected:
            raise RevisionConflict("Archive directory changed; reload the library.")
        return value

    def list(self, expected: str | None = None) -> tuple[LegacyArchive, ...]:
        value = self._selected_root(expected)
        if not value:
            return ()
        root = directory(value)
        separate(root, self._private)
        result = []
        for path in root.iterdir():
            if path.suffix.lower() != ".zip":
                continue
            try:
                validate_component(path.name)
                is_dir, size = safe_stat(path)
                if not is_dir:
                    result.append(LegacyArchive(path.name, size))
            except (PackageError, OSError):
                continue
        return tuple(sorted(result, key=lambda archive: archive.name.casefold()))

    def import_one(
        self,
        name: str,
        target: TargetProfile,
        destination: DestinationDetails,
        *,
        expected_directory: str | None = None,
    ) -> Project:
        validate_component(name)
        if Path(name).suffix.lower() != ".zip":
            raise PackageError("Select a ZIP archive from the configured library.")
        root = directory(self._selected_root(expected_directory))
        separate(root, self._private)
        path = root / name
        try:
            is_dir, size = safe_stat(path)
        except OSError as error:
            raise PackageError("Selected archive is no longer available.") from error
        if is_dir:
            raise PackageError("Select a regular ZIP file.")
        self._limits.check_archive(size)
        with TemporaryDirectory(prefix="ovgme-legacy-") as temporary:
            staged = Path(temporary) / name
            with path.open("rb") as source, staged.open("xb") as sink:
                copy_exact(source, sink, size)
            return self._projects.import_archive(staged, target, destination=destination)
