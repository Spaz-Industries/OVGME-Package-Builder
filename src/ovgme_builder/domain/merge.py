"""Explicit mapping and immutable merge decisions."""

from collections.abc import Collection
from dataclasses import dataclass

from ovgme_builder.domain.comparison import Change, ComparisonRow
from ovgme_builder.domain.package import PayloadEntry
from ovgme_builder.domain.paths import PackageError, PathIndex, path_parts


def map_entries(
    entries: tuple[PayloadEntry, ...], source: str, destination: str
) -> dict[str, PayloadEntry]:
    if source:
        path_parts(source)
        if not any(e.path == source and e.directory for e in entries):
            raise PackageError("Source root must be an existing folder in the update")
    if destination:
        path_parts(destination)
    mapped = {}
    for entry in entries:
        if source and not entry.path.startswith(source + "/"):
            continue
        relative = entry.path[len(source) + 1 :] if source else entry.path
        path = f"{destination}/{relative}" if destination else relative
        mapped[path] = entry
    if not mapped:
        raise PackageError("The selected source root is empty")
    if destination:
        parts = path_parts(destination)
        for index in range(1, len(parts) + 1):
            folder = "/".join(parts[:index])
            mapped[folder] = PayloadEntry(folder, True)
    return mapped


@dataclass(frozen=True)
class MergePreview:
    current: tuple[PayloadEntry, ...]
    incoming: dict[str, PayloadEntry]
    rows: tuple[ComparisonRow, ...]

    def select(
        self, replace_paths: Collection[str], remove_paths: Collection[str]
    ) -> dict[str, tuple[PayloadEntry, bool]]:
        """Map final paths to original entries and whether to copy from the update."""
        current = {entry.path: entry for entry in self.current}
        changed = {row.path for row in self.rows if row.change == Change.CHANGED}
        removable = {
            row.path
            for row in self.rows
            if row.change == Change.REMOVE and not current[row.path].directory
        }
        if not set(replace_paths) <= changed or not set(remove_paths) <= removable:
            raise PackageError("Invalid merge decisions; review the update again")
        final = {
            path: (entry, False) for path, entry in current.items() if path not in remove_paths
        }
        for path, entry in self.incoming.items():
            if path not in current or path in replace_paths:
                final[path] = (entry, True)
        return final


def validate_mapping(
    current: tuple[PayloadEntry, ...], incoming: dict[str, PayloadEntry], max_entries: int
) -> None:
    index = PathIndex(max_entries)
    existing = {entry.path: entry for entry in current}
    for entry in current:
        index.add(entry.path, entry.directory)
    for path, entry in incoming.items():
        if path in existing:
            if existing[path].directory != entry.directory:
                raise PackageError(f"File/directory conflict: {path!r}")
        else:
            index.add(path, entry.directory)
