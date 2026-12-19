"""Tags, which no write path can carry.

A tag is an inline attachment, `com.apple.notes.inlinetextattachment.hashtag`,
with its name in ZALTTEXT. Typing `#hub` and a space creates one. Pasting or
writing the same characters gives plain text, and there is no scripting API for
tags at all. `body of note` renders a tag as a bare `<br>`, so a
working set holds a line break where the tag was, and every body write replaces
the tag with that line break.

A paste edit of a real note once lost its tag this way. The
regression check saw `hashtags_in_body: 1 -> 0` and rolled back, and the rollback
went through the same paste and lost the tag again. So the edit failed safely and
the tag was gone anyway. This module is where notekit stops that from happening:
first by refusing every body write on a tagged note before anything is written,
then, for the paths made safe, by typing the tags back in.
"""

from __future__ import annotations

import html as html_module
import json
import os
import re
import secrets
import string
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import bodymap, chips, protobuf
from .db import INLINE_HASHTAG, Note, Store

#: Typing tags back is built and passed a full live run on an earlier bridge.
#: The bridge was then hardened, keys only with Notes in front and focus proved
#: on the very editor, and the hardened bridge has not yet completed a live run:
#: three attempts stopped safely in setup. Until `tests/live_tags_roundtrip.py`
#: passes on it, `edit --finish ui` refuses unless this is set to 1. The
#: default, `--finish native`, does not need it.
SWITCH = "NOTEKIT_TAG_TYPING"


def typing_enabled() -> bool:
    return os.environ.get(SWITCH) == "1"


@dataclass(frozen=True)
class Tag:
    """One tag on a note, where it sits, and whether it is in the text at all."""

    name: str
    identifier: str | None
    #: UTF-16 offset of the tag's U+FFFC in the note text, or None for a row
    #: with no anchor left in the text.
    position: int | None

    @property
    def anchored(self) -> bool:
        return self.position is not None


def located(store: Store, note: Note) -> list[Tag]:
    """The note's tags in document order, followed by any unanchored rows.

    Positions come from the attribute runs, the only place a tag's position is
    recorded. Matching run to row is by identifier, so a tag is never confused
    with the note-link chip it renders identically to in the body.
    """
    rows = {
        a.identifier: a for a in note.attachments if a.is_hashtag and a.identifier
    }
    blob = store.body_blob(note.pk)
    runs = protobuf.attachment_runs(blob) if blob else []

    out: list[Tag] = []
    seen: set[str] = set()
    for run in runs:
        row = rows.get(run.identifier)
        if row is None or not row.hashtag_name:
            continue
        out.append(Tag(row.hashtag_name, run.identifier, run.start))
        seen.add(run.identifier)
    for identifier, row in rows.items():
        if identifier not in seen and row.hashtag_name:
            out.append(Tag(row.hashtag_name, identifier, None))
    return out


def phrase(names: list[str]) -> str:
    """`#hub`, `#hub and #prj`, `#a, #b and #c`."""
    names = list(names)
    if not names:
        return "none"
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def refusal(names: list[str]) -> str:
    """Why a body write is refused on a tagged note, naming what it would lose."""
    return (
        f"this note holds {len(names)} tag(s), {phrase(names)}. A tag is an "
        f"inline attachment, not text: the body read returns it as a line "
        f"break, and a pasted or written `#name` is plain text. This write "
        f"would replace every one of them with a line break. To change the "
        f"body, use `notekit read` and `notekit edit`, which write the tags "
        f"back natively."
    )


def in_working_set(directory: Path) -> list[str]:
    """The tags a working set's inventory says the source note carried.

    Read from `attachments.json`. A working set written before tags had their
    own kind lists them as `other` with the hashtag UTI, so both are accepted.
    Returns [] when there is no inventory, which is the case for a plain HTML
    file rather than a working set.
    """
    path = directory / "attachments.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    out = []
    for entry in payload.get("inventory", []):
        if entry.get("kind") == "hashtag" or entry.get("uti") == INLINE_HASHTAG:
            if entry.get("anchored", True):
                out.append(entry.get("name") or entry.get("title") or "#?")
    return out


# ---- working sets -----------------------------------------------------
#
# A working set carries each tag as a placeholder where the body had a bare
# `<br>`, the way images are carried as `<img data-notekit="NN">`:
#
#     <div>Type: <img data-notekit-tag="#hub">  </div>
#
# Keeping the placeholder keeps the tag, moving it moves the tag, deleting it
# deletes the tag on purpose, and writing a new one adds a tag. Which `<br>` is
# the tag comes from `bodymap.align`, never from a guess, so a body that does
# not line up gets no placeholders and the note stays refused.

PLACEHOLDER = re.compile(r'<img\s+data-notekit-tag="([^"]*)"\s*/?>', re.IGNORECASE)

#: What Notes accepts as one tag: a hash and then no space, hash or markup. A
#: comma ends a tag as it is typed and a parenthesis does not, so
#: neither is allowed inside a name written into a working set.
NAME = re.compile(r"^#[^\s#<>\"'&,()]+$")


def placeholder(name: str) -> str:
    return f'<img data-notekit-tag="{html_module.escape(name, quote=True)}">'


def placeholders_in(body: str) -> list[str]:
    """The tag names a body asks for, in document order."""
    return [html_module.unescape(m.group(1)) for m in PLACEHOLDER.finditer(body)]


def valid_name(name: str) -> bool:
    return bool(NAME.match(name))


def same(name: str) -> str:
    """The form two tag names are compared in.

    Notes treats tags case-insensitively: typing `#NKALPHA` into a note where
    `#nkalpha` exists stored `#nkalpha`. Comparing exact case would
    call that a lost tag and roll back a write that did what was asked.
    """
    return name.casefold()


def missing(expected: list[str], got: list[str]) -> list[str]:
    """Names in `expected` that `got` lacks, counting repeats."""
    return sorted(
        (Counter(map(same, expected)) - Counter(map(same, got))).elements()
    )


@dataclass
class Placed:
    """A body with its tags' `<br>`s turned into placeholders."""

    body: str
    #: Identifiers of the tags that got a placeholder.
    placed: set[str]
    #: Why none could be placed, or None.
    failure: str | None = None


def place(
    raw_body: str,
    text: str,
    runs: list[protobuf.AttachmentRun],
    urls: dict[str, str],
    found: list[Tag],
    chips_found: list[chips.Chip] = (),
) -> Placed:
    """Replace each anchored tag's and note-link chip's `<br>` with its placeholder.

    Both in one pass, because both render as a bare `<br>` and the alignment
    that tells them apart is made once, on the body as read.
    """
    anchored = [t for t in found if t.anchored and t.identifier]
    linked = [c for c in chips_found if c.anchored and c.identifier]
    if not anchored and not linked:
        return Placed(raw_body, set())
    result = bodymap.align(raw_body, text, runs, urls)
    if not result.ok:
        return Placed(raw_body, set(), result.failure)
    edits = [
        (*result.spans[t.identifier], placeholder(t.name), t.identifier)
        for t in anchored
        if t.identifier in result.spans
    ]
    edits += [
        (*result.spans[c.identifier], chips.placeholder(c), c.identifier)
        for c in linked
        if c.identifier in result.spans
    ]
    body = raw_body
    for start, end, html, _ in sorted(edits, key=lambda e: e[0], reverse=True):
        body = body[:start] + html + body[end:]
    return Placed(body, {ident for _, _, _, ident in edits})


def context(store: Store, note: Note) -> tuple[str, list, dict[str, str], list[Tag]]:
    """Everything `place` needs about a note: text, runs, preview URLs, tags."""
    blob = store.body_blob(note.pk)
    text = protobuf.note_text(blob) if blob else ""
    runs = protobuf.attachment_runs(blob) if blob else []
    urls = {
        a.identifier: a.url
        for a in note.attachments
        if a.is_url_preview and a.identifier and a.url
    }
    return text, runs, urls, located(store, note)


def place_in_note(store: Store, note: Note, raw_body: str) -> Placed:
    text, runs, urls, found = context(store, note)
    return place(raw_body, text, runs, urls, found, chips.located(store, note))


def inventory(directory: Path) -> list[dict]:
    """The hashtag entries of a working set's attachments.json."""
    path = directory / "attachments.json"
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [
        e
        for e in payload.get("inventory", [])
        if e.get("kind") == "hashtag" or e.get("uti") == INLINE_HASHTAG
    ]


@dataclass
class Intent:
    """What a body asks for, against what the note holds now."""

    intended: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)


def intent(body: str, entries: list[dict], current: list[Tag]) -> Intent:
    """Check a body's placeholders against the inventory and the live note.

    Three things refuse. A tag the read could not place has no placeholder to
    keep, so writing would drop it with nothing to say it was meant. A tag the
    note holds now that the working set never saw means the working set is
    stale, and writing it would drop that tag too. And a placeholder that is not
    a tag name cannot be typed.
    """
    out = Intent(intended=placeholders_in(body))
    known = {e.get("identifier") for e in entries if e.get("identifier")}
    unplaced = [
        e.get("name") or e.get("title") or "#?"
        for e in entries
        if e.get("anchored", True) and not e.get("placed", False)
    ]
    if unplaced:
        out.refusals.append(
            f"the read could not place {len(unplaced)} tag(s), {phrase(unplaced)}, "
            f"in body.html, so the working set cannot carry them."
        )
    unseen = [t.name for t in current if t.anchored and t.identifier not in known]
    if unseen:
        out.refusals.append(
            f"the note now holds {len(unseen)} tag(s) the working set does not "
            f"know about, {phrase(unseen)}. Read it again."
        )
    bad = [n for n in out.intended if not valid_name(n)]
    if bad:
        out.refusals.append(
            f"{len(bad)} placeholder(s) do not hold a tag name: {bad[:5]}. A "
            f"name is a # followed by no space, comma or parenthesis."
        )
    had = [t.name for t in current if t.anchored]
    out.removed = missing(had, out.intended)
    out.added = missing(out.intended, had)
    return out


@dataclass
class Marked:
    """A body whose placeholders are now unique text markers."""

    body: str
    #: (marker, tag name), in document order.
    marks: list[tuple[str, str]] = field(default_factory=list)
    #: (marker, UUID of the note a chip opens), in document order.
    links: list[tuple[str, str]] = field(default_factory=list)


def mark(body: str) -> Marked:
    """Swap each tag and note-link placeholder for a marker no other note can contain.

    The marker is what proves the caret's position before a tag is typed: the
    bridge selects it, reads the selection back, and refuses unless it is exactly
    the marker. Letters and digits only, so neither a paste nor a set body
    changes it, as measured on both paths. The native helper
    finds each marker in the text the same way, exactly once or not at all.
    """
    run = "".join(secrets.choice(string.ascii_uppercase) for _ in range(6))
    marks: list[tuple[str, str]] = []
    links: list[tuple[str, str]] = []

    def swap(m: re.Match) -> str:
        marker = f"QZ{run}{len(marks) + len(links):02d}ZQ"
        marks.append((marker, html_module.unescape(m.group(1))))
        return marker

    def swap_link(m: re.Match) -> str:
        marker = f"QZ{run}{len(marks) + len(links):02d}ZQ"
        links.append((marker, html_module.unescape(m.group(1)).upper()))
        return marker

    body = PLACEHOLDER.sub(swap, body)
    return Marked(chips.PLACEHOLDER.sub(swap_link, body), marks, links)
