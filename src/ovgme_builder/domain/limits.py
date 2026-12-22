"""Central configurable limits for both import and export (classic ZIP only)."""

from dataclasses import dataclass

from ovgme_builder.domain.package import PackagePlan
from ovgme_builder.domain.paths import PackageError

CLASSIC_ZIP_MAX = 2_000_000_000


@dataclass(frozen=True)
class ArchiveLimits:
    max_archive_bytes: int = CLASSIC_ZIP_MAX
    max_total_bytes: int = 1_000_000_000
    max_file_bytes: int = 1_000_000_000
    max_entries: int = 50_000
    max_ratio: int = 250
    max_metadata_bytes: int = 1_048_576
    max_central_bytes: int = 16_777_216

    def __post_init__(self) -> None:
        limits = (
            self.max_archive_bytes,
            self.max_total_bytes,
            self.max_file_bytes,
            self.max_entries,
            self.max_ratio,
            self.max_metadata_bytes,
            self.max_central_bytes,
        )
        if any(type(limit) is not int or limit <= 0 for limit in limits):
            raise PackageError("Archive limits must be positive integers")
        if self.max_archive_bytes > CLASSIC_ZIP_MAX or self.max_total_bytes > CLASSIC_ZIP_MAX:
            raise PackageError("ZIP64 is not supported until verified against the client")
        if self.max_entries >= 65_535:
            raise PackageError("ZIP64 entry count is not supported")

    def check_count(self, count: int) -> None:
        if count > self.max_entries:
            raise PackageError("Archive entry count exceeds limit")

    def check_archive(self, size: int) -> None:
        if size > self.max_archive_bytes:
            raise PackageError("Compressed archive size exceeds limit")

    def check_central(self, size: int) -> None:
        if size > self.max_central_bytes:
            raise PackageError("ZIP central directory size exceeds limit")

    def check_entry(self, size: int, compressed: int, *, metadata: bool = False) -> None:
        if size > self.max_file_bytes or (metadata and size > self.max_metadata_bytes):
            raise PackageError("Entry size exceeds limit")
        if size > max(1, compressed) * self.max_ratio:
            raise PackageError("Entry compression ratio exceeds limit")

    def check_total(self, size: int) -> None:
        if size > self.max_total_bytes:
            raise PackageError("Total expanded size exceeds limit")

    def check_plan(self, plan: PackagePlan) -> None:
        self.check_count(len(plan.archive_names))
        total = 0
        for entry in plan.entries:
            self.check_entry(entry.size, entry.size)
            total += entry.size
        for data in plan.metadata.metadata_files().values():
            self.check_entry(len(data), len(data), metadata=True)
            total += len(data)
        self.check_total(total)
