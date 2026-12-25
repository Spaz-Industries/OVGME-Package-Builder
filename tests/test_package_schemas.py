from contextlib import closing
from dataclasses import FrozenInstanceError
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from typing import cast
from unittest import TestCase

from ovgme_builder.application.schemas import SchemaCatalog
from ovgme_builder.domain.package import TargetProfile
from ovgme_builder.domain.paths import PackageError
from ovgme_builder.domain.schemas import PackageSchema, SchemaNotFound
from ovgme_builder.infrastructure.sqlite_projects import SQLiteProjectRepository


class PackageSchemaTests(TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "projects.sqlite3"
        self.catalog = SchemaCatalog(SQLiteProjectRepository(self.path))

    def test_builtin_layouts_are_stable_and_protected(self) -> None:
        expected = {
            "builtin-dcs-aircraft": (TargetProfile.SAVED_GAMES, "Mods/aircraft"),
            "builtin-dcs-liveries": (TargetProfile.SAVED_GAMES, "Liveries"),
            "builtin-dcs-missions": (TargetProfile.SAVED_GAMES, "Missions"),
            "builtin-dcs-scripts": (TargetProfile.SAVED_GAMES, "Scripts"),
            "builtin-dcs-terrain-module": (TargetProfile.INSTALLATION, "Mods/terrains"),
            "builtin-generic": (TargetProfile.GENERIC, ""),
        }
        actual = {schema.id: (schema.target, schema.prefix) for schema in self.catalog.list()}
        self.assertEqual(actual, expected)
        schema = self.catalog.get("builtin-dcs-aircraft", 1)
        self.assertTrue(schema.builtin)
        with self.assertRaises(FrozenInstanceError):
            schema.prefix = "Elsewhere"  # type: ignore[misc]
        with self.assertRaises(PackageError):
            self.catalog.add(schema)
        with self.assertRaises(PackageError):
            self.catalog.add(
                PackageSchema("builtin-future", 1, "Reserved", TargetProfile.GENERIC, "Mods")
            )
        with self.assertRaises(SchemaNotFound):
            self.catalog.get(schema.id, 2)

    def test_custom_versions_persist_and_do_not_overwrite(self) -> None:
        first = PackageSchema("custom-aircraft", 1, "Aircraft", TargetProfile.GENERIC, "mods")
        second = PackageSchema("custom-aircraft", 2, "Aircraft", TargetProfile.GENERIC, "add-ons")
        self.catalog.add(first)
        self.catalog.add(second)
        reopened = SchemaCatalog(SQLiteProjectRepository(self.path))
        self.assertEqual(reopened.get(first.id, 1), first)
        self.assertEqual(reopened.get(first.id, 2), second)
        self.assertIn(first, reopened.list())
        self.assertIn(second, reopened.list())
        self.assertFalse(first.builtin)
        with self.assertRaises(PackageError):
            reopened.add(PackageSchema(first.id, 1, "Changed", first.target, "other"))
        self.assertEqual(reopened.get(first.id, 1), first)
        with self.assertRaises(SchemaNotFound):
            reopened.get("missing", 1)

    def test_existing_v5_database_is_migrated_without_touching_data(self) -> None:
        with closing(connect(self.path)) as db, db:
            db.execute("DROP TABLE project_revision_schemas")
            db.execute("DROP TABLE package_schemas")
            db.execute("PRAGMA user_version = 5")
            db.execute("INSERT INTO settings VALUES ('test-key', 'untouched')")
        reopened = SQLiteProjectRepository(self.path)
        with reopened.transaction() as records:
            self.assertEqual(records.setting("test-key"), "untouched")
        with closing(connect(self.path)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 8)
        self.assertTrue(SchemaCatalog(reopened).get("builtin-dcs-aircraft", 1).builtin)

    def test_unsafe_path_and_bad_metadata_are_rejected(self) -> None:
        for prefix in (
            "/Mods",
            "C:/Mods",
            "Mods/../aircraft",
            "Mods\\aircraft",
            "Mods/CON",
            "Mods/",
            "Mods//aircraft",
        ):
            with self.subTest(prefix=prefix), self.assertRaises(PackageError):
                PackageSchema("custom", 1, "Valid", TargetProfile.GENERIC, prefix)
        for schema_id in ("", "UPPER", "../bad", "x" * 65):
            with self.subTest(schema_id=schema_id), self.assertRaises(PackageError):
                PackageSchema(schema_id, 1, "Valid", TargetProfile.GENERIC, "")
        for version in (0, -1, 2**63, True):
            with self.subTest(version=version), self.assertRaises(PackageError):
                PackageSchema("custom", version, "Valid", TargetProfile.GENERIC, "")
            with self.assertRaises(PackageError):
                self.catalog.get("custom", version)
        for label in (" ", "bad\nlabel", "x" * 121):
            with self.subTest(label=label), self.assertRaises(PackageError):
                PackageSchema("custom", 1, label, TargetProfile.GENERIC, "")
        with self.assertRaises(PackageError):
            PackageSchema("custom", 1, "Valid", cast(TargetProfile, "unknown"), "")
