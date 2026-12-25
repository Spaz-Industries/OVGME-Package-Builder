"""Pure, preview-only normalization of package payloads against a pinned schema.

All inputs and destinations are relative paths. Archive wrappers are explicitly
identified by the caller; the selected destination profile is never remapped.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum

from ovgme_builder.domain.package import PackageMetadata, PackagePlan, PayloadEntry
from ovgme_builder.domain.paths import PackageError, PathIndex, path_parts, windows_key
from ovgme_builder.domain.schemas import PackageSchema


class MappingStatus(StrEnum):
    UNCHANGED = "unchanged"
    MOVED = "moved"
    STRUCTURAL = "structural"
    AMBIGUOUS = "ambiguous"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class RootMapping:
    """Map a source subtree (after removing the archive wrapper) to an exact root.

    Empty source/destination denotes the respective payload root. The destination
    is relative to the configured deployment root, not relative to the schema.
    """

    source: str
    destination: str

    def __post_init__(self) -> None:
        _parts(self.source)
        _parts(self.destination)


@dataclass(frozen=True)
class PathMapping:
    source: PayloadEntry
    destination: PayloadEntry | None
    status: MappingStatus


@dataclass(frozen=True)
class LayoutPlan:
    schema: PackageSchema | None
    metadata: PackageMetadata
    archive_wrapper: str | None
    mappings: tuple[PathMapping, ...]
    suggested_rules: tuple[RootMapping, ...]
    errors: tuple[str, ...]
    package: PackagePlan | None
    draft: bool = False

    @property
    def ready(self) -> bool:
        return self.package is not None or self.draft

    def require_package(self) -> PackagePlan:
        """Return only a completely validated preview, never a partial tree."""
        if self.package is None:
            raise PackageError("Resolve layout ambiguities or conflicts before using the plan")
        return self.package


def _parts(path: str) -> tuple[str, ...]:
    return path_parts(path) if path else ()


def _keys(path: str) -> tuple[str, ...]:
    return tuple(windows_key(part) for part in _parts(path))


def _ancestors(key: tuple[str, ...]) -> Iterable[tuple[str, ...]]:
    return (key[:length] for length in range(len(key), -1, -1))


def _canonical(entry: PayloadEntry, prefix: tuple[str, ...]) -> bool:
    key = _keys(entry.path)
    if key[: len(prefix)] == prefix:
        return len(key) > len(prefix) or entry.directory or not prefix
    return entry.directory and prefix[: len(key)] == key


def _unwrap(
    entries: tuple[PayloadEntry, ...], wrapper: str | None
) -> tuple[tuple[PayloadEntry, PayloadEntry | None], ...]:
    if wrapper is not None and len(path_parts(wrapper)) != 1:
        raise PackageError("Archive wrapper must be a single directory name")
    index = PathIndex()
    result: list[tuple[PayloadEntry, PayloadEntry | None]] = []
    for entry in entries:
        index.add(entry.path, entry.directory)
        if wrapper is None:
            result.append((entry, entry))
            continue
        parts = path_parts(entry.path)
        if parts[0] != wrapper:
            raise PackageError(f"Entry is outside the selected archive wrapper: {entry.path!r}")
        if len(parts) == 1:
            if not entry.directory:
                raise PackageError("Archive wrapper must be a directory")
            result.append((entry, None))
        else:
            result.append((entry, replace(entry, path="/".join(parts[1:]))))
    return tuple(result)


class _Rules:
    """Index disjoint source roots and their ancestor directories."""

    def __init__(self, rules: tuple[RootMapping, ...], entries: tuple[PayloadEntry, ...]):
        self.by_root: dict[tuple[str, ...], RootMapping] = {}
        self.parents: set[tuple[str, ...]] = set()
        available = {key for entry in entries for key in _ancestors(_keys(entry.path))}
        for rule in sorted(rules, key=lambda item: len(_parts(item.source))):
            key = _keys(rule.source)
            if key not in available:
                raise PackageError(f"Mapping source does not exist: {rule.source!r}")
            if any(parent in self.by_root for parent in _ancestors(key)):
                raise PackageError(f"Overlapping mapping sources: {rule.source!r}")
            self.by_root[key] = rule
            self.parents.update(tuple(_ancestors(key))[1:])

    def match(self, path: str) -> RootMapping | None:
        return next(
            (self.by_root[key] for key in _ancestors(_keys(path)) if key in self.by_root), None
        )


def _map_entry(
    source: PayloadEntry,
    entry: PayloadEntry | None,
    rules: _Rules,
    prefix: tuple[str, ...],
) -> PathMapping:
    if entry is None:
        return PathMapping(source, None, MappingStatus.STRUCTURAL)
    rule = rules.match(entry.path)
    if rule is None:
        if _canonical(entry, prefix):
            return PathMapping(source, entry, MappingStatus.UNCHANGED)
        if entry.directory and _keys(entry.path) in rules.parents:
            return PathMapping(source, None, MappingStatus.STRUCTURAL)
        return PathMapping(source, None, MappingStatus.AMBIGUOUS)
    suffix = _parts(entry.path)[len(_parts(rule.source)) :]
    destination = "/".join((*_parts(rule.destination), *suffix))
    if not destination and entry.directory:
        return PathMapping(source, None, MappingStatus.STRUCTURAL)
    mapped = replace(entry, path=destination)
    status = MappingStatus.UNCHANGED if mapped.path == entry.path else MappingStatus.MOVED
    # Root-wide rules must not relocate already-canonical files into a second prefix.
    if prefix and _canonical(entry, prefix) and status == MappingStatus.MOVED:
        status = MappingStatus.CONFLICT
    if not _canonical(mapped, prefix):
        status = MappingStatus.CONFLICT
    return PathMapping(source, mapped, status)


def _suggest(entries: tuple[PayloadEntry, ...], prefix: str) -> tuple[RootMapping, ...]:
    """Suggest retaining a sole unwrapped directory; never infer wrapper removal."""
    roots = {path_parts(entry.path)[0] for entry in entries}
    if len(roots) != 1 or not prefix:
        return ()
    root = next(iter(roots))
    if windows_key(root) == _keys(prefix)[0]:
        return ()
    if not any(entry.path.startswith(root + "/") for entry in entries):
        return ()
    return (RootMapping("", prefix),)


def _finalize(
    metadata: PackageMetadata, mappings: tuple[PathMapping, ...], *, allow_draft: bool
) -> tuple[tuple[PathMapping, ...], tuple[str, ...], PackagePlan | None]:
    """Validate all proposed destinations, collecting conflicts without publishing."""
    index = PathIndex()
    errors: list[str] = []
    checked = []
    for mapping in mappings:
        try:
            if mapping.status == MappingStatus.CONFLICT:
                raise PackageError(f"Mapping violates the selected schema: {mapping.source.path!r}")
            if mapping.destination is not None:
                index.add(mapping.destination.path, mapping.destination.directory)
        except PackageError as error:
            errors.append(str(error))
            mapping = replace(mapping, status=MappingStatus.CONFLICT)
        checked.append(mapping)
    if any(mapping.status == MappingStatus.AMBIGUOUS for mapping in checked):
        errors.append("Explicit mapping required for unresolved paths")
    if errors:
        return tuple(checked), tuple(errors), None
    entries = tuple(mapping.destination for mapping in checked if mapping.destination is not None)
    if allow_draft and not any(not entry.directory for entry in entries):
        try:
            for entry in entries:
                path_parts(f"{metadata.name}/{entry.path}")
        except PackageError as error:
            return tuple(checked), (str(error),), None
        return tuple(checked), (), None
    try:
        # Existing package rules also validate the archive wrapper and root metadata namespace.
        package = PackagePlan(metadata, entries)
    except PackageError as error:
        return tuple(checked), (str(error),), None
    return tuple(checked), (), package


def plan_layout(
    metadata: PackageMetadata,
    schema: PackageSchema | None,
    entries: Iterable[PayloadEntry],
    *,
    archive_wrapper: str | None = None,
    rules: tuple[RootMapping, ...] = (),
    allow_draft: bool = False,
) -> LayoutPlan:
    """Preview a complete, deterministic mapping without reading or writing files.

    For known OvGME input, the caller removes root metadata from the manifest
    and supplies its wrapper explicitly. For raw ZIPs, pass the full payload tree
    without a wrapper unless the user has explicitly identified one.
    Unsafe input and invalid rule definitions raise PackageError; unresolved or
    conflicting output produces a non-ready plan. A suggestion is not approval.
    """
    if schema is not None and metadata.target != schema.target:
        raise PackageError("Schema destination profile does not match the package")
    prefix = schema.prefix if schema is not None else ""
    source = tuple(sorted(entries, key=lambda entry: entry.path))
    unwrapped = _unwrap(source, archive_wrapper)
    payload = tuple(entry for _, entry in unwrapped if entry is not None)
    indexed_rules = _Rules(rules, payload)
    mappings = tuple(
        _map_entry(original, entry, indexed_rules, _keys(prefix)) for original, entry in unwrapped
    )
    checked, errors, package = _finalize(metadata, mappings, allow_draft=allow_draft)
    suggestions = _suggest(payload, prefix) if not rules and errors else ()
    draft = allow_draft and not errors and package is None
    return LayoutPlan(
        schema, metadata, archive_wrapper, checked, suggestions, errors, package, draft
    )


def validate_canonical_layout(
    metadata: PackageMetadata, schema: PackageSchema | None, entries: Iterable[PayloadEntry]
) -> None:
    """Validate committed deployment-relative paths without changing them.

    Empty drafts and ancestor directories are permitted during editing;
    package/export validation separately requires at least one file.
    """
    if schema is None:
        return
    if metadata.target != schema.target:
        raise PackageError("Schema destination profile does not match the package")
    prefix = _keys(schema.prefix)
    for entry in entries:
        if not _canonical(entry, prefix):
            raise PackageError(
                f"Path is outside the selected schema ({schema.prefix}): {entry.path!r}. "
                "Choose a canonical folder or review the package layout."
            )
