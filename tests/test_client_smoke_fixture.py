from pathlib import Path
from zipfile import ZipFile

import pytest

from ovgme_builder.domain.package import TargetProfile
from scripts.client_smoke import ADD, ADDED, MODIFIED, ORIGINAL, REPLACE, check, prepare


def test_fixture_generation_and_checker(tmp_path: Path) -> None:
    root = tmp_path / "smoke"
    prepare(root)
    check(root, enabled=False)
    with pytest.raises(FileExistsError):
        prepare(root)
    for target in TargetProfile:
        profile = root / target.value
        with ZipFile(profile / "mods" / f"Phase 1 {target.value}.zip") as archive:
            assert archive.read("VERSION.txt") == b"1.2.3"
            assert archive.read(f"Phase 1 {target.value}/{REPLACE.as_posix()}") == MODIFIED
            assert archive.read(f"Phase 1 {target.value}/{ADD.as_posix()}") == ADDED
        # Test the checker, not OvGME: the actual client smoke is manual.
        (profile / "target" / REPLACE).write_bytes(MODIFIED)
        (profile / "target" / ADD).write_bytes(ADDED)
    check(root, enabled=True)
    with pytest.raises(AssertionError):
        check(root, enabled=False)
    for target in TargetProfile:
        profile = root / target.value
        (profile / "target" / REPLACE).write_bytes(ORIGINAL)
        (profile / "target" / ADD).unlink()
    check(root, enabled=False)
