"""Decide which write path a note is allowed to take.

Classification reads the attachment inventory from the database, never the body
HTML, because the body HTML is exactly the channel that lies. A note that reads
back as plain text can still hold four internal note-links.

The rule behind the table: a headless `set body` write is permitted only when
everything in the note survives an HTML round trip. Measured on this account,
that excludes far more than images.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .db import Note


class Risk(str, Enum):
    PLAIN = "plain"
    RICH = "rich"
    LINKED = "linked"
    TAGGED = "tagged"
    CHECKLIST = "checklist"
    LOCKED = "locked"
    SHARED = "shared"


class Path(str, Enum):
    HEADLESS = "headless"
    PASTE = "paste"
    REFUSE = "refuse"


#: Why each class is where it is, shown to the user by `notekit inspect`.
REASONS = {
    Risk.PLAIN: "No attachments and no inline objects. An HTML round trip is safe.",
    Risk.RICH: (
        "Holds images, tables or link previews. A headless write flattens link "
        "previews to plain anchors and reorders attachments."
    ),
    Risk.LINKED: (
        "Holds internal note-links, chips that body of note returns as a line "
        "break. The native path never touches them. On the others, edit writes "
        "the body with a marker where each chip goes, then puts the chips back "
        "through Notes' own model layer, and append and rename refuse. copy "
        "always refuses."
    ),
    Risk.TAGGED: (
        "Holds tags. A tag is an inline attachment, not text: the body read "
        "returns it as a line break and no body write puts it back. The "
        "native path never touches it. On the others, edit writes the body with "
        "a marker where each tag goes, then writes the tags over the markers "
        "through Notes' own model layer, with Notes.app left open, and append "
        "and rename refuse. copy always refuses."
    ),
    Risk.CHECKLIST: (
        "Holds a checklist. The headless and paste paths lose checked state, so "
        "only the native path takes it."
    ),
    Risk.LOCKED: "Password protected. Not readable or writable by any tool here.",
    Risk.SHARED: "Shared with other people. A write affects their copy too.",
}

ALLOWED = {
    Risk.PLAIN: Path.HEADLESS,
    Risk.RICH: Path.PASTE,
    # The body goes headless when nothing else stops it, and the chips and tags
    # are then put back natively. A linked or tagged note that is also rich
    # takes the paste path for its body, which the ordering below gives it.
    Risk.LINKED: Path.HEADLESS,
    Risk.TAGGED: Path.HEADLESS,
    Risk.CHECKLIST: Path.REFUSE,
    Risk.LOCKED: Path.REFUSE,
    Risk.SHARED: Path.REFUSE,
}


@dataclass
class Classification:
    risks: list[Risk] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def primary(self) -> Risk:
        """The most restrictive class present."""
        order = [
            Risk.LOCKED,
            Risk.SHARED,
            Risk.CHECKLIST,
            Risk.RICH,
            Risk.LINKED,
            Risk.TAGGED,
            Risk.PLAIN,
        ]
        for risk in order:
            if risk in self.risks:
                return risk
        return Risk.PLAIN

    @property
    def path(self) -> Path:
        return ALLOWED[self.primary]

    @property
    def reason(self) -> str:
        return REASONS[self.primary]

    def explain(self) -> list[str]:
        return [f"{r.value}: {REASONS[r]}" for r in self.risks]


def classify(
    note: Note, locked: bool = False, shared: bool = False
) -> Classification:
    counts = {
        "images": sum(1 for a in note.attachments if a.is_image),
        "url_previews": sum(1 for a in note.attachments if a.is_url_preview),
        "tables": sum(1 for a in note.attachments if a.is_table),
        "note_links": sum(1 for a in note.attachments if a.is_note_link),
        "hashtags": sum(1 for a in note.attachments if a.is_hashtag),
        "attachments": len(note.attachments),
    }
    risks: list[Risk] = []
    if locked:
        risks.append(Risk.LOCKED)
    if shared:
        risks.append(Risk.SHARED)
    # Before this class existed a note whose only special content was a tag
    # classified as plain and went headless, which replaced the tag with a line
    # break, and the restore that followed was a `set body` that could not bring
    # it back. Counted from rows, as note-links are, which errs towards caution.
    if counts["hashtags"]:
        risks.append(Risk.TAGGED)
    if counts["note_links"]:
        risks.append(Risk.LINKED)
    if counts["images"] or counts["tables"] or counts["url_previews"]:
        risks.append(Risk.RICH)
    if not risks:
        risks.append(Risk.PLAIN)
    return Classification(risks=risks, counts=counts)
