"""Compare project snapshots through storage's bounded hashing port."""

from collections.abc import Callable

from ovgme_builder.domain.comparison import Change, ComparisonRow
from ovgme_builder.domain.package import PayloadEntry


def compare_payloads(
    current: tuple[PayloadEntry, ...],
    selected: tuple[PayloadEntry, ...],
    current_digest: Callable[[PayloadEntry], str],
    selected_digest: Callable[[PayloadEntry], str],
) -> tuple[ComparisonRow, ...]:
    """Exact relative paths; case-only renames appear as remove/add."""
    before = {entry.path: entry for entry in current}
    after = {entry.path: entry for entry in selected}
    return tuple(
        _compare(path, before.get(path), after.get(path), current_digest, selected_digest)
        for path in sorted(before.keys() | after.keys())
    )


def _compare(
    path: str,
    before: PayloadEntry | None,
    after: PayloadEntry | None,
    current_digest: Callable[[PayloadEntry], str],
    selected_digest: Callable[[PayloadEntry], str],
) -> ComparisonRow:
    if before is None:
        return ComparisonRow(path, Change.ADD)
    if after is None:
        return ComparisonRow(path, Change.REMOVE)
    if before.directory != after.directory:
        return ComparisonRow(path, Change.CHANGED, detail="File/folder type changes")
    if before.directory:
        return ComparisonRow(path, Change.IDENTICAL, detail="Folder")
    identical = before.size == after.size and current_digest(before) == selected_digest(after)
    return ComparisonRow(path, Change.IDENTICAL if identical else Change.CHANGED)
