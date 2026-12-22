"""Generate disposable client-interoperability fixtures and check destination bytes.

This is not an OvGME client emulator. The real Windows client must enable and disable
each generated archive between the check commands described in the documentation.
"""

import argparse
from pathlib import Path

from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine

REPLACE = Path("Mods/aircraft/OVGMEPhase1/replaced.txt")
ADD = Path("Mods/aircraft/OVGMEPhase1/added.txt")
ORIGINAL = b"original synthetic target bytes\n"
MODIFIED = b"replacement synthetic mod bytes\n"
ADDED = b"new synthetic mod bytes\n"


def prepare(root: Path) -> None:
    """Create a new disposable workspace; never reuse or modify an existing one."""
    root.mkdir(exist_ok=False)
    engine = ZipPackageEngine()
    for target in TargetProfile:
        profile = root / target.value
        source = profile / "source"
        destination = profile / "target"
        mods = profile / "mods"
        (source / REPLACE.parent).mkdir(parents=True)
        (destination / REPLACE.parent).mkdir(parents=True)
        mods.mkdir()
        (profile / "backup").mkdir()
        (destination / REPLACE).write_bytes(ORIGINAL)
        (source / REPLACE).write_bytes(MODIFIED)
        (source / ADD).write_bytes(ADDED)
        metadata = PackageMetadata(
            f"Phase 1 {target.value}", target, "1.2.3", "Synthetic smoke fixture", "Spaz Industries"
        )
        print(engine.export(source, metadata, mods))


def check(root: Path, *, enabled: bool) -> None:
    for target in TargetProfile:
        destination = root / target.value / "target"
        expected = MODIFIED if enabled else ORIGINAL
        if (destination / REPLACE).read_bytes() != expected:
            raise AssertionError(f"{target}: replacement file does not match expected bytes")
        addition = destination / ADD
        if enabled and addition.read_bytes() != ADDED:
            raise AssertionError(f"{target}: added file does not match expected bytes")
        if not enabled and addition.exists():
            raise AssertionError(f"{target}: added file remained after disable")
        for name in ("README.txt", "VERSION.txt"):
            if (destination / name).exists():
                raise AssertionError(f"{target}: root metadata was installed: {name}")
        print(f"{target}: {'enabled' if enabled else 'disabled'} bytes verified")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "check-enabled", "check-disabled"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.directory)
    else:
        check(args.directory, enabled=args.action == "check-enabled")


if __name__ == "__main__":
    main()
