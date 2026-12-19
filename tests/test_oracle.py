"""The oracle on a note that has no body row at all.

Four notes in a real account are genuinely empty, and `ZICNOTEDATA` holds no row
for them. `measure` used to build its stand-in `BodyFacts` positionally, so every
field added to that dataclass moved the crash closer, and by the time an export
walked all 89 notes it raised `TypeError` on exactly those four. Nothing else in
the suite reads a bodyless note, which is why it went unseen.
"""

from __future__ import annotations

from notekit import oracle, protobuf
from notekit.db import Note


class BodylessStore:
    """The two calls `measure` makes, for a note with no body blob."""

    def body_blob(self, note_pk: int) -> bytes | None:
        return None


def test_empty_body_facts_is_constructible():
    facts = protobuf.BodyFacts.empty()
    assert facts.text_length == 0
    assert facts.as_dict()["inline_links"] == 0


def test_measure_survives_a_note_with_no_body_row():
    note = Note(pk=1, title="empty", folder_pk=2, trashed=False,
                created=None, modified=None)
    measured = oracle.measure(BodylessStore(), note)
    assert measured.text_length == 0
    assert measured.attachments == 0
    assert measured.note_link_targets == []
