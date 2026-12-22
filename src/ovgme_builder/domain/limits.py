"""Central configurable limits for both import and export (classic ZIP only)."""

from dataclasses import dataclass

from ovgme_builder.domain.package import PackagePlan
from ovgme_builder.domain.paths import PackageError

# Stay below the unsigned 32-bit ZIP sentinel and leave archive overhead headroom.
CLASSIC_ZIP_MAX = 4_000_000_000
DEFAULT_PAYLOAD_MAX = 3_900_000_000
# Highly repetitive valid DEFLATE payloads can exceed 1,000:1.
# Per-file and total expanded-byte limits remain independent.
DEFAULT_COMPRESSION_RATIO = 1_100


@dataclass(frozen=True)
class ArchiveLimits:
    max_archive_bytes: int = CLASSIC_ZIP_MAX
    max_total_bytes: int = DEFAULT_PAYLOAD_MAX
    max_file_bytes: int = DEFAULT_PAYLOAD_MAX
    max_entries: int = 50_000
    max_ratio: int = DEFAULT_COMPRESSION_RATIO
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
        if max(self.max_archive_bytes, self.max_total_bytes, self.max_file_bytes) > CLASSIC_ZIP_MAX:
            raise PackageError("Archive limits exceed the supported classic ZIP capacity (4 GB)")
        if self.max_entries >= 65_535:
            raise PackageError("ZIP64 entry count is not supported")

    def check_count(self, count: int) -> None:
        if count > self.max_entries:
            raise PackageError(f"Archive entry count exceeds limit ({self.max_entries:,} entries)")

    def check_archive(self, size: int) -> None:
        if size > self.max_archive_bytes:
            raise PackageError(
                "Compressed archive size exceeds limit "
                f"({size:,} > {self.max_archive_bytes:,} bytes)"
            )

    def check_central(self, size: int) -> None:
        if size > self.max_central_bytes:
            raise PackageError("ZIP central directory size exceeds limit")

    def check_entry(self, size: int, compressed: int, *, metadata: bool = False) -> None:
        if size > self.max_file_bytes or (metadata and size > self.max_metadata_bytes):
            maximum = (
                min(self.max_file_bytes, self.max_metadata_bytes)
                if metadata
                else self.max_file_bytes
            )
            raise PackageError(f"Entry size exceeds limit ({size:,} > {maximum:,} bytes)")
        if size > max(1, compressed) * self.max_ratio:
            raise PackageError(
                "Entry compression ratio exceeds limit "
                f"({size / max(1, compressed):,.1f}:1 > {self.max_ratio:,}:1; "
                f"expanded {size:,} bytes, compressed {compressed:,} bytes)"
            )

    def check_total(self, size: int) -> None:
        if size > self.max_total_bytes:
            raise PackageError(
                f"Total expanded size exceeds limit ({size:,} > {self.max_total_bytes:,} bytes)"
            )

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
