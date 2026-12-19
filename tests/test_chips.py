"""Note-link chips travel through a working set the way tags do.

A chip renders as a bare `<br>` in a body read, exactly as a tag does. These
prove the pure half of carrying one: the chip's `<br>` becomes a placeholder
naming the note it opens, a tag next to it stays a tag, each placeholder
becomes a marker, and the oracle tells a chip removed on purpose from one lost.
"""

from __future__ import annotations

from notekit import chips, protobuf, tags
from notekit.oracle import Oracle
from tests.blob import Att, body_blob, tag

HUB = "11111111-1111-1111-1111-111111111111"
CHIP = "33333333-3333-3333-3333-333333333333"
TARGET = "5A3C7E21-9B0D-4F6A-8C2E-1D4B6F8A0C3E"
OTHER = "0F0F0F0F-0000-4000-8000-000000000001"

RAW = "<div>Hub</div>\n<div>Type: <br> see <br></div>\n"
SEGMENTS = ("Hub\nType: ", tag(HUB), " see ",
            Att(CHIP, "com.apple.notes.inlinetextattachment.link"), "\n")


def located():
    blob = body_blob(*SEGMENTS)
    text = protobuf.note_text(blob)
    runs = protobuf.attachment_runs(blob)
    at = {r.identifier: r.start for r in runs}
    return text, runs, [tags.Tag("#hub", HUB, at[HUB])], [
        chips.Chip(TARGET, "Weekend", CHIP, at[CHIP])]


def test_read_places_a_chip_and_a_tag_each_where_its_br_was():
    text, runs, found, found_chips = located()
    placed = tags.place(RAW, text, runs, {}, found, found_chips)
    assert placed.failure is None
    assert placed.placed == {HUB, CHIP}
    assert (f'<div>Type: <img data-notekit-tag="#hub"> see '
            f'<img data-notekit-link="{TARGET}" alt="Weekend"></div>') in placed.body
    assert chips.placeholders_in(placed.body) == [TARGET]
    assert tags.placeholders_in(placed.body) == ["#hub"]


def test_marking_keeps_tags_and_links_apart_with_unique_markers():
    text, runs, found, found_chips = located()
    marked = tags.mark(tags.place(RAW, text, runs, {}, found, found_chips).body)
    assert [name for _, name in marked.marks] == ["#hub"]
    assert [note for _, note in marked.links] == [TARGET]
    markers = [m for m, _ in marked.marks + marked.links]
    assert len(set(markers)) == 2
    assert all(m in marked.body for m in markers)
    assert "data-notekit" not in marked.body


def test_a_link_placeholder_is_read_whatever_its_alt_text_or_case():
    body = (f'<img data-notekit-link="{TARGET.lower()}">'
            f'<img data-notekit-link="{OTHER}" alt="Renamed &amp; moved">')
    assert chips.placeholders_in(body) == [TARGET, OTHER]


def test_intent_says_what_is_kept_removed_and_added():
    current = [chips.Chip(TARGET, "Weekend", CHIP, 10)]
    entries = [{"kind": "note-link", "identifier": CHIP, "placed": True, "anchored": True}]
    body = f'<div><img data-notekit-link="{OTHER}"></div>'
    want = chips.intent(body, entries, current)
    assert not want.refusals
    assert want.removed == [TARGET]
    assert want.added == [OTHER]


def test_intent_refuses_a_chip_the_read_could_not_place_or_never_saw():
    current = [chips.Chip(TARGET, "Weekend", CHIP, 10)]
    unplaced = [{"kind": "note-link", "identifier": CHIP, "placed": False, "anchored": True}]
    assert chips.intent("", unplaced, current).refusals
    assert chips.intent(f'<img data-notekit-link="{TARGET}">', [], current).refusals
    bad = chips.intent('<img data-notekit-link="not-a-uuid">', [], []).refusals
    assert any("UUID" in r for r in bad)


def oracle(targets: list[str]) -> Oracle:
    return Oracle(
        note_pk=1, title="t", folder_pk=1, trashed=False,
        text_length=10, text_sha256="x", attachments=len(targets),
        referenced_attachments=len(targets), images=0, referenced_images=0,
        url_previews=0, tables=0, note_links=len(targets), note_link_targets=targets,
        anchors=len(targets), note_links_in_body=len(targets),
    )


def test_a_chip_removed_on_purpose_is_not_loss_and_one_lost_is():
    before, after = oracle([TARGET, OTHER]), oracle([OTHER])
    assert before.regressions(after, intended_links=[OTHER]) == []
    lost = before.regressions(after, intended_links=[TARGET, OTHER])
    assert any("note-link targets lost" in line for line in lost)
    assert before.regressions(after)  # with no working set, any loss is loss
