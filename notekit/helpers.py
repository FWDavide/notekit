"""Where notekit finds its two Swift helpers, in a clone or installed.

`notekit-bridge` drives the paste path, and `notekit-native` writes tags,
note-links and sizes through Notes' own model layer. A clone builds both into
`bridge/.build/release`; an install (the Homebrew formula in
`packaging/homebrew`) puts them beside notekit's own Python, in the
environment's `bin`. Nothing else locates them.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

#: Where a clone builds them: `cd bridge && swift build -c release`.
SOURCE = Path(__file__).resolve().parent.parent / "bridge/.build/release"


def candidates(name: str) -> list[Path]:
    """Every place a helper may be, in the order they are tried."""
    places = []
    override = os.environ.get("NOTEKIT_HELPERS")
    if override:
        places.append(Path(override).expanduser() / name)
    places.append(Path(sys.prefix) / "bin" / name)
    places.append(SOURCE / name)
    on_path = shutil.which(name)
    if on_path:
        places.append(Path(on_path))
    return places


def find(name: str) -> Path:
    """The first place the helper exists, or the clone's path if none does,
    so a message about a missing helper names where to build it."""
    for place in candidates(name):
        if place.is_file() and os.access(place, os.X_OK):
            return place
    return SOURCE / name


def missing(name: str) -> str:
    """What to say when a helper cannot be found."""
    return (
        f"the {name} helper is not installed. In a clone, build it with "
        f"`cd bridge && swift build -c release`; installed with Homebrew, "
        f"reinstall notekit. Set NOTEKIT_HELPERS to a folder holding it to "
        f"use another build."
    )
