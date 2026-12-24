"""Stage the approved multi-resolution BIFROST VECTOR Windows icon."""

import sys
from pathlib import Path
from shutil import copyfile

ICON = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "ovgme_builder"
    / "static"
    / "brand"
    / "bifrost-vector.ico"
)


def write_icon(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    copyfile(ICON, path)


if __name__ == "__main__":
    write_icon(Path(sys.argv[1]))
