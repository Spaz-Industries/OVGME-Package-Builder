"""Resolve the version of the running application, not stale install metadata."""

import sys
import tomllib
from importlib.metadata import version
from pathlib import Path
from typing import cast


def application_version() -> str:
    """Use frozen build data, the source checkout, or installed wheel metadata."""
    package = Path(__file__).resolve().parent
    if getattr(sys, "frozen", False):
        # A stable filename is replaced on upgrade, unlike versioned dist-info folders.
        return (package / "_build_version.txt").read_text(encoding="ascii").strip()
    if package.parent.name == "src":
        manifest = package.parent.parent / "pyproject.toml"
        if manifest.is_file():
            return cast(
                str, tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]["version"]
            )
    return version("ovgme-package-builder")
