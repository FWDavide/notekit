"""Note-link chips, which no body write can carry, put back natively.

A note-link chip is an inline attachment, `com.apple.notes.inlinetextattachment.link`,
whose token is the `applenotes:note/<uuid>` URL of the note it opens and whose
alt text is that note's title, kept current when the target is renamed.
`body of note` renders it as a bare `<br>`, exactly as it renders
a tag, so every body write replaced each chip with a line break, and a paste
edit of a linked note lost its chips and could not roll them back.

This module mirrors `tags.py`. A working set carries each chip as a placeholder
where the body had its `<br>`:

    <div>See <img data-notekit-link="5A3C7E21-9B0D-4F6A-8C2E-1D4B6F8A0C3E" alt="Weekend"></div>

Keeping the placeholder keeps the chip, moving it moves it, deleting it removes
the chip on purpose, and writing a new one with another note's UUID adds a chip
to that note. The alt text is for the reader: Notes shows the target's current
title whatever it says. Which `<br>` is a chip comes from `bodymap.align`, the
same way as for tags, never from a guess.

The body goes in with a marker where each chip belongs, then the native helper
replaces each marker with a chip made by Notes' own factory, which on a copy of
the store matched a chip Notes made, column for column.
"""

from __future__ import annotations

import html as html_module
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import protobuf
from .db import INLINE_LINK, Note, Store


@dataclass(frozen=True)
class Chip:
    """One note-link chip, the note it opens, and where it sits."""

    #: The UUID of the note it opens, uppercase.
    target: str
    title: str | None
    identifier: str | None
    #: UTF-16 offset of its U+FFFC in the note text, or None for a row with no
    #: anchor left in the text.
    position: int | None

    @property
    def anchored(self) -> bool:
        return self.position is not None


def located(store: Store, note: Note) -> list[Chip]:
    """The note's chips in document order, then any unanchored rows."""
    rows = {
        a.identifier: a
        for a in note.attachments
        if a.is_note_link and a.identifier and a.target_note_uuid
    }
    blob = store.body_blob(note.pk)
    runs = protobuf.attachment_runs(blob) if blob else []
    out: list[Chip] = []
    seen: set[str] = set()
    for run in runs:
        row = rows.get(run.identifier)
        if row is None:
            continue
        out.append(Chip(row.target_note_uuid, row.alt_text, run.identifier, run.start))
        seen.add(run.identifier)
    for identifier, row in rows.items():
        if identifier not in seen:
            out.append(Chip(row.target_note_uuid, row.alt_text, identifier, None))
    return out


# ---- working sets -----------------------------------------------------------

PLACEHOLDER = re.compile(
    r'<img\s+data-notekit-link="([^"]*)"(?:\s+alt="[^"]*")?\s*/?>', re.IGNORECASE
)
UUID = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def placeholder(chip: Chip) -> str:
    alt = html_module.escape(chip.title or "", quote=True)
    return f'<img data-notekit-link="{chip.target}" alt="{alt}">'


def placeholders_in(body: str) -> list[str]:
    """The note UUIDs a body links to, uppercase, in document order."""
    return [html_module.unescape(m.group(1)).upper() for m in PLACEHOLDER.finditer(body)]


def missing(expected: list[str], got: list[str]) -> list[str]:
    """Targets in `expected` that `got` lacks, counting repeats."""
    up = lambda xs: Counter(x.upper() for x in xs)  # noqa: E731
    return sorted((up(expected) - up(got)).elements())


def inventory(directory: Path) -> list[dict]:
    """The note-link entries of a working set's attachments.json."""
    path = directory / "attachments.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [
        e for e in payload.get("inventory", [])
        if e.get("kind") == "note-link" or e.get("uti") == INLINE_LINK
    ]


def in_working_set(directory: Path) -> list[str]:
    """The targets a working set's inventory says the source note linked to."""
    return [e.get("target") or "?" for e in inventory(directory) if e.get("anchored", True)]


@dataclass
class Intent:
    """What a body asks for, against what the note holds now."""

    intended: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)


def intent(body: str, entries: list[dict], current: list[Chip]) -> Intent:
    """Check a body's link placeholders against the inventory and the live note.

    Refuses as `tags.intent` does: a chip the read could not place, a chip the
    working set never saw, and a placeholder that does not hold a note UUID.
    Whether each target exists is the helper's check, made before it writes.
    """
    out = Intent(intended=placeholders_in(body))
    known = {e.get("identifier") for e in entries if e.get("identifier")}
    unplaced = [
        e.get("title") or e.get("target") or "?"
        for e in entries
        if e.get("anchored", True) and e.get("identifier") and not e.get("placed", False)
    ]
    if unplaced:
        out.refusals.append(
            f"the read could not place {len(unplaced)} note-link(s) in body.html "
            f"({', '.join(map(repr, unplaced[:3]))}), so the working set cannot carry them."
        )
    unseen = [c for c in current if c.anchored and c.identifier not in known]
    if unseen:
        out.refusals.append(
            f"the note now holds {len(unseen)} note-link(s) the working set does not "
            f"know about. Read it again."
        )
    bad = [t for t in out.intended if not UUID.match(t)]
    if bad:
        out.refusals.append(
            f"{len(bad)} note-link placeholder(s) do not hold a note UUID: {bad[:3]}."
        )
    had = [c.target for c in current if c.anchored]
    out.removed = missing(had, out.intended)
    out.added = missing(out.intended, had)
    return out


def describe(intent: Intent, current: list[Chip]) -> list[str]:
    """Lines for the dry run."""
    titles = {c.target: c.title for c in current}
    name = lambda t: repr(titles.get(t) or t)  # noqa: E731
    lines = [f"{len([c for c in current if c.anchored])} now, {len(intent.intended)} after"]
    if intent.removed:
        lines.append(f"removing the link(s) to {', '.join(map(name, intent.removed))} on purpose")
    if intent.added:
        lines.append(f"adding link(s) to {', '.join(intent.added)}")
    return lines
