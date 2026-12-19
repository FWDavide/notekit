"""A generated test image.

The live tests need a real image to prove attachments survive a write. They used
to borrow one out of a decomposed personal note, which made the suite depend on
someone's private data. This builds a valid PNG at run time instead.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path


def write_png(path: Path, width: int = 64, height: int = 64) -> Path:
    """Write a small valid PNG. Big enough that Notes treats it as an image."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        data = kind + payload
        return struct.pack(">I", len(payload)) + data + struct.pack(
            ">I", zlib.crc32(data) & 0xFFFFFFFF
        )

    rows = b"".join(
        b"\x00" + bytes(
            value
            for x in range(width)
            for value in ((x * 4) % 256, (y * 4) % 256, 128)
        )
        for y in range(height)
    )
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return path
