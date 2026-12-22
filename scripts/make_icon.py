"""Generate the original blue package mark as a multi-size Windows ICO."""

import struct
import sys
import zlib
from pathlib import Path


def _chunk(kind: bytes, content: bytes) -> bytes:
    return (
        struct.pack(">I", len(content))
        + kind
        + content
        + struct.pack(">I", zlib.crc32(kind + content))
    )


def _pixel(x: int, y: int, size: int) -> bytes:
    u, v = (x + 0.5) / size, (y + 0.5) / size
    corner_x, corner_y = max(0.16 - u, u - 0.84, 0), max(0.16 - v, v - 0.84, 0)
    if corner_x**2 + corner_y**2 > 0.16**2:
        return bytes((0, 0, 0, 0))
    outline = 0.25 <= u <= 0.75 and 0.22 <= v <= 0.78
    inner = 0.30 < u < 0.70 and 0.27 < v < 0.73
    tape = 0.44 <= u <= 0.56 and 0.24 <= v <= 0.52
    if (outline and not inner) or tape:
        return bytes((255, 255, 255, 255))
    return bytes((23, 102, 190, 255))


def _png(size: int) -> bytes:
    scan = b"".join(b"\0" + b"".join(_pixel(x, y, size) for x in range(size)) for y in range(size))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">2I5B", size, size, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(scan))
        + _chunk(b"IEND", b"")
    )


def write_icon(path: Path) -> None:
    sizes = (16, 32, 48, 256)
    images = [_png(size) for size in sizes]
    offset = 6 + 16 * len(sizes)
    entries = []
    for size, content in zip(sizes, images, strict=True):
        entries.append(
            struct.pack("<4B2H2I", size % 256, size % 256, 0, 0, 1, 32, len(content), offset)
        )
        offset += len(content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<3H", 0, 1, len(sizes)) + b"".join(entries + images))


if __name__ == "__main__":
    write_icon(Path(sys.argv[1]))
