"""Phase 3A: schema planning is deterministic, conservative and side-effect free."""

import pytest

from ovgme_builder.domain.package import PackageMetadata, PayloadEntry, TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schema_mapping import MappingStatus, RootMapping, plan_layout
from ovgme_builder.domain.schemas import BUILTIN_SCHEMAS, PackageSchema

AIRCRAFT = next(schema for schema in BUILTIN_SCHEMAS if schema.id == "builtin-dcs-aircraft")
META = PackageMetadata("F-8E-Crusader", TargetProfile.SAVED_GAMES, version="1.2")
PREFIX = AIRCRAFT.prefix
FILE = PayloadEntry("F-8E-Crusader/entry.lua", size=123)


def test_unwrapped_aircraft_requires_approval_and_preserves_size() -> None:
    source = (FILE, PayloadEntry("F-8E-Crusader/Textures", directory=True))
    preview = plan_layout(META, AIRCRAFT, source)
    assert not preview.ready
    assert preview.suggested_rules == (RootMapping("", PREFIX),)
    assert all(mapping.status == MappingStatus.AMBIGUOUS for mapping in preview.mappings)
    with pytest.raises(PackageError, match="Resolve layout"):
        preview.require_package()
    approved = plan_layout(META, AIRCRAFT, source, rules=preview.suggested_rules)
    package = approved.require_package()
    assert approved.schema == AIRCRAFT
    assert approved.metadata is META
    assert package.entries == (
        PayloadEntry(f"{PREFIX}/F-8E-Crusader/Textures", directory=True),
        PayloadEntry(f"{PREFIX}/F-8E-Crusader/entry.lua", size=123),
    )
    assert "F-8E-Crusader/Mods/aircraft/F-8E-Crusader/entry.lua" in package.archive_names
    assert source[0] == FILE
    assert all(mapping.status == MappingStatus.MOVED for mapping in approved.mappings)
    again = plan_layout(META, AIRCRAFT, package.entries)
    assert again.require_package() == package
    assert all(mapping.status == MappingStatus.UNCHANGED for mapping in again.mappings)
    assert approved == plan_layout(META, AIRCRAFT, reversed(source), rules=preview.suggested_rules)


def test_canonical_archive_wrapper_and_metadata_are_separate() -> None:
    wrapper = "OldPackage"
    entries = (
        PayloadEntry(wrapper, True),
        PayloadEntry(f"{wrapper}/Mods", True),
        PayloadEntry(f"{wrapper}/{PREFIX}", True),
        PayloadEntry(f"{wrapper}/{PREFIX}/F-8E-Crusader/entry.lua", size=42),
        PayloadEntry(f"{wrapper}/{PREFIX}/F-8E-Crusader/README.txt", size=12),
    )
    plan = plan_layout(META, AIRCRAFT, entries, archive_wrapper=wrapper)
    assert plan.archive_wrapper == wrapper
    assert plan.ready and not plan.errors
    assert plan.mappings[0].status == MappingStatus.STRUCTURAL
    assert plan.require_package().entries[0] == PayloadEntry("Mods", True)
    assert (
        "F-8E-Crusader/Mods/aircraft/F-8E-Crusader/README.txt"
        in plan.require_package().archive_names
    )
    assert "VERSION.txt" in plan.require_package().archive_names


@pytest.mark.parametrize("wrapper", ["bad/wrapper", "../x", ""])
def test_invalid_wrapper(wrapper: str) -> None:
    with pytest.raises(PackageError):
        plan_layout(META, AIRCRAFT, [FILE], archive_wrapper=wrapper)


def test_wrapper_does_not_discard_unrelated_entries() -> None:
    with pytest.raises(PackageError, match="outside"):
        plan_layout(
            META, AIRCRAFT, [FILE, PayloadEntry("extra.txt")], archive_wrapper="F-8E-Crusader"
        )
    with pytest.raises(PackageError, match="directory"):
        plan_layout(META, AIRCRAFT, [PayloadEntry("wrapper")], archive_wrapper="wrapper")


def test_explicit_wrapped_root_flat_files_and_structural_marker() -> None:
    entries = (PayloadEntry("download", True), PayloadEntry("download/entry.lua", size=9))
    plan = plan_layout(
        META,
        AIRCRAFT,
        entries,
        archive_wrapper="download",
        rules=(RootMapping("", f"{PREFIX}/F-8E-Crusader"),),
    )
    assert plan.require_package().entries == (
        PayloadEntry(f"{PREFIX}/F-8E-Crusader/entry.lua", size=9),
    )


def test_generic_preserves_payload_and_can_explicitly_strip_outer_folder() -> None:
    meta = PackageMetadata("Generic", TargetProfile.GENERIC)
    schema = BUILTIN_SCHEMAS[0]
    entries = (PayloadEntry("outer", True), PayloadEntry("outer/README.txt", size=1))
    assert plan_layout(meta, None, entries).require_package().entries == entries
    assert plan_layout(meta, schema, entries).require_package().entries == entries
    # A generic schema preserves the layout unless explicitly requested otherwise.
    plan = plan_layout(meta, schema, entries, rules=(RootMapping("outer", ""),))
    assert plan.mappings[0].status == MappingStatus.STRUCTURAL
    assert plan.require_package().entries == (PayloadEntry("README.txt", size=1),)


def test_custom_schema_uses_same_rules_as_builtin() -> None:
    schema = PackageSchema("custom", 4, "Custom", TargetProfile.GENERIC, "Data/Plugins")
    meta = PackageMetadata("Example", TargetProfile.GENERIC)
    plan = plan_layout(
        meta,
        schema,
        [PayloadEntry("plugin.bin", size=77)],
        rules=(RootMapping("", "Data/Plugins"),),
    )
    assert plan.schema is schema
    assert plan.require_package().entries == (PayloadEntry("Data/Plugins/plugin.bin", size=77),)


def test_mixed_tree_needs_explicit_mapping_without_double_prefix() -> None:
    canonical = PayloadEntry(f"{PREFIX}/Already/entry.lua", size=12)
    entries = (FILE, canonical)
    ambiguous = plan_layout(META, AIRCRAFT, entries)
    assert not ambiguous.ready and not ambiguous.suggested_rules
    broad = plan_layout(META, AIRCRAFT, entries, rules=(RootMapping("", PREFIX),))
    assert not broad.ready
    assert any(row.status == MappingStatus.CONFLICT for row in broad.mappings)
    precise = plan_layout(
        META,
        AIRCRAFT,
        entries,
        rules=(RootMapping("F-8E-Crusader", f"{PREFIX}/F-8E-Crusader"),),
    )
    assert precise.ready
    assert canonical in precise.require_package().entries


def test_partial_prefix_is_not_assumed_and_file_at_prefix_is_invalid() -> None:
    for path in ("Mods/F-8E-Crusader/entry.lua", PREFIX, "entry.lua"):
        plan = plan_layout(META, AIRCRAFT, [PayloadEntry(path)])
        assert not plan.ready and not plan.suggested_rules


def test_canonical_detection_is_case_insensitive_but_preserves_spelling() -> None:
    entry = PayloadEntry("mods/AIRCRAFT/F-8E/entry.lua")
    assert plan_layout(META, AIRCRAFT, [entry]).require_package().entries == (entry,)


def test_explicit_subtree_mapping_preserves_every_file_and_handles_ancestor_markers() -> None:
    entries = (
        PayloadEntry("outer", True),
        PayloadEntry("outer/sub", True),
        PayloadEntry("outer/sub/entry.lua", size=9),
        PayloadEntry("outer/other.txt", size=7),
    )
    rules = (RootMapping("outer/sub", f"{PREFIX}/Jet"),)
    partial = plan_layout(META, AIRCRAFT, entries, rules=rules)
    assert not partial.ready
    assert partial.mappings[0].status == MappingStatus.STRUCTURAL
    complete = plan_layout(
        META,
        AIRCRAFT,
        entries,
        rules=(*rules, RootMapping("outer/other.txt", f"{PREFIX}/Jet/other.txt")),
    )
    assert complete.require_package().entries == (
        PayloadEntry(f"{PREFIX}/Jet", True),
        PayloadEntry(f"{PREFIX}/Jet/entry.lua", size=9),
        PayloadEntry(f"{PREFIX}/Jet/other.txt", size=7),
    )


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ("Jet/entry.lua", "Jet/entry.lua", "duplicate"),
        ("Jet/entry.lua", "jet/entry.lua", "collision"),
        ("Jet", "Jet/entry.lua", "File/directory"),
        ("Café/file", "Cafe\u0301/file", "collision"),
    ],
)
def test_conflicting_destinations_are_not_publishable(
    first: str, second: str, message: str
) -> None:
    plan = plan_layout(
        META,
        AIRCRAFT,
        (PayloadEntry("one"), PayloadEntry("two")),
        rules=(RootMapping("one", f"{PREFIX}/{first}"), RootMapping("two", f"{PREFIX}/{second}")),
    )
    assert not plan.ready
    assert any(message in error for error in plan.errors)
    assert any(mapping.status == MappingStatus.CONFLICT for mapping in plan.mappings)


@pytest.mark.parametrize(
    "rules",
    [
        (RootMapping("missing", PREFIX),),
        (RootMapping("", PREFIX), RootMapping("F-8E-Crusader", PREFIX)),
        (RootMapping("F-8E-Crusader", PREFIX), RootMapping("f-8e-crusader", PREFIX)),
    ],
)
def test_invalid_rule_sets(rules: tuple[RootMapping, ...]) -> None:
    with pytest.raises(PackageError, match="source"):
        plan_layout(META, AIRCRAFT, [FILE], rules=rules)


@pytest.mark.parametrize("path", ["../bad", "C:/bad", "a/CON", "a\\b", "/absolute"])
def test_unsafe_mapping_paths(path: str) -> None:
    with pytest.raises(PackageError):
        RootMapping(path, PREFIX)
    with pytest.raises(PackageError):
        RootMapping("", path)


def test_explicit_destination_outside_schema_is_rejected() -> None:
    plan = plan_layout(META, AIRCRAFT, [FILE], rules=(RootMapping("", "Other"),))
    assert not plan.ready
    assert plan.mappings[0].status == MappingStatus.CONFLICT


def test_unsafe_source_tree_and_target_mismatch() -> None:
    with pytest.raises(PackageError, match="collision"):
        plan_layout(META, AIRCRAFT, [FILE, PayloadEntry("f-8e-crusader/other")])
    with pytest.raises(PackageError, match="profile"):
        plan_layout(PackageMetadata("Jet", TargetProfile.INSTALLATION), AIRCRAFT, [FILE])


def test_empty_payload_never_creates_package() -> None:
    plan = plan_layout(META, AIRCRAFT, [PayloadEntry(PREFIX, True)])
    assert not plan.ready
    assert any("at least one file" in error for error in plan.errors)


def test_reserved_archive_root_metadata_cannot_be_package_name() -> None:
    with pytest.raises(PackageError, match="reserved"):
        PackageMetadata("readme.txt", TargetProfile.SAVED_GAMES)


def test_archive_path_limit_includes_final_wrapper() -> None:
    entry = PayloadEntry("/".join(["dir"] * 63 + ["entry.lua"]))
    plan = plan_layout(META, None, [entry])
    assert not plan.ready
    assert any("nesting" in error for error in plan.errors)
