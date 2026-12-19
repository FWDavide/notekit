"""Tags are measured, named, and never written over silently.

A paste edit once lost a note's tag. The oracle saw
`hashtags_in_body: 1 -> 0` and rolled back, and the rollback pasted a body that
held a line break where the tag had been, so the tag was lost twice. Nothing
refused up front, because a note whose only special content was a tag classified
as `plain`, and the oracle counted tags without naming them.

These tests pin the safety net: the tag is located, named, counted as loss when
it goes, and every command that writes a body refuses a tagged note before it
snapshots, converts or sends a keystroke.
"""

from __future__ import annotations

import json
from pathlib import Path

from notekit import oracle, protobuf, tags
from notekit.db import Note
from tests.blob import body_blob, chip, chip_row, tag, tag_row

HUB = "11111111-1111-1111-1111-111111111111"
PRJ = "22222222-2222-2222-2222-222222222222"
HUB2 = "33333333-3333-3333-3333-333333333333"
CHIP = "44444444-4444-4444-4444-444444444444"
GONE = "55555555-5555-5555-5555-555555555555"
TARGET = "5A3C7E21-9B0D-4F6A-8C2E-1D4B6F8A0C3E"


class FakeStore:
    """The calls `measure` and `tags.located` make."""

    def __init__(self, blobs: dict[int, bytes]):
        self.blobs = blobs

    def body_blob(self, note_pk: int) -> bytes | None:
        return self.blobs.get(note_pk)


def note(pk: int = 1, attachments=()) -> Note:
    return Note(
        pk=pk,
        title="Hub",
        folder_pk=2,
        trashed=False,
        created=None,
        modified=None,
        attachments=list(attachments),
    )


def tagged_note():
    """`Hub\\nType: #hub  🔱 #prj` plus a chip, the shape of a real hub note."""
    blob = body_blob(
        "Hub\nType: ", tag(HUB), "  🔱 ", tag(PRJ), "\n", chip(CHIP), "\n"
    )
    n = note(
        attachments=[
            tag_row(10, 1, HUB, "#hub"),
            tag_row(11, 1, PRJ, "#prj"),
            chip_row(12, 1, CHIP, TARGET),
        ]
    )
    return n, FakeStore({1: blob})


# ---- locating ---------------------------------------------------------


def test_attachment_runs_give_utf16_positions_and_kinds():
    _, store = tagged_note()
    runs = protobuf.attachment_runs(store.body_blob(1))
    assert [(r.identifier, r.start) for r in runs] == [
        (HUB, 10),
        # 🔱 is one character to Python and two UTF-16 code units to Notes.
        (PRJ, 16),
        (CHIP, 18),
    ]
    assert runs[0].uti.endswith(".hashtag")
    assert runs[2].uti.endswith(".link")


def test_the_positions_point_at_the_attachment_character():
    _, store = tagged_note()
    blob = store.body_blob(1)
    units = protobuf.note_text(blob).encode("utf-16-le")
    for run in protobuf.attachment_runs(blob):
        assert units[run.start * 2 : run.start * 2 + 2].decode("utf-16-le") == protobuf.OBJECT_REPLACEMENT


def test_a_hashtag_row_is_recognised_and_named():
    row = tag_row(1, 1, HUB, "#hub")
    assert row.is_hashtag and not row.is_note_link
    assert row.hashtag_name == "#hub"
    assert not chip_row(2, 1, CHIP, TARGET).is_hashtag


def test_a_tag_name_falls_back_to_the_token():
    row = tag_row(1, 1, HUB, "#hub")
    row.alt_text = None
    assert row.hashtag_name == "#hub"


def test_located_lists_tags_in_document_order_with_positions():
    n, store = tagged_note()
    found = tags.located(store, n)
    assert [(t.name, t.position) for t in found] == [("#hub", 10), ("#prj", 16)]
    assert all(t.anchored for t in found)


def test_a_row_with_no_anchor_is_listed_last_and_unanchored():
    n, store = tagged_note()
    n.attachments.append(tag_row(13, 1, GONE, "#old"))
    found = tags.located(store, n)
    assert found[-1].name == "#old"
    assert not found[-1].anchored


# ---- the oracle -------------------------------------------------------


def test_the_oracle_names_the_anchored_tags():
    n, store = tagged_note()
    n.attachments.append(tag_row(13, 1, GONE, "#old"))
    measured = oracle.measure(store, n)
    assert measured.hashtags == ["#hub", "#prj"]
    assert measured.hashtags_in_body == 2


def test_losing_a_tag_is_a_regression_by_name():
    n, store = tagged_note()
    before = oracle.measure(store, n)
    after_blob = body_blob("Hub\nType: \n  🔱 ", tag(PRJ), "\n", chip(CHIP), "\n")
    after = oracle.measure(FakeStore({1: after_blob}), n)
    assert any("tags lost: ['#hub']" in r for r in before.regressions(after))


def test_swapping_one_tag_for_another_is_still_loss():
    """The count stays the same, which is why the names are measured."""
    n, store = tagged_note()
    before = oracle.measure(store, n)
    n.attachments.append(tag_row(13, 1, HUB2, "#other"))
    after_blob = body_blob(
        "Hub\nType: ", tag(HUB2), "  🔱 ", tag(PRJ), "\n", chip(CHIP), "\n"
    )
    after = oracle.measure(FakeStore({1: after_blob}), n)
    assert after.hashtags_in_body == before.hashtags_in_body
    assert any("tags lost: ['#hub']" in r for r in before.regressions(after))


def test_losing_one_of_two_identical_tags_is_loss():
    n = note(attachments=[tag_row(10, 1, HUB, "#hub"), tag_row(11, 1, HUB2, "#hub")])
    before = oracle.measure(FakeStore({1: body_blob("a ", tag(HUB), " b ", tag(HUB2))}), n)
    after = oracle.measure(FakeStore({1: body_blob("a ", tag(HUB), " b ")}), n)
    assert before.hashtags == ["#hub", "#hub"]
    assert any("tags lost: ['#hub']" in r for r in before.regressions(after))


def test_an_unchanged_note_has_no_tag_regression():
    n, store = tagged_note()
    measured = oracle.measure(store, n)
    assert measured.regressions(measured) == []


def test_an_old_snapshot_oracle_without_tag_names_still_loads():
    n, store = tagged_note()
    data = json.loads(oracle.measure(store, n).to_json())
    del data["hashtags"]
    assert oracle.Oracle(**data).hashtags == []


# ---- working sets -----------------------------------------------------


def _inventory(directory: Path, entries: list[dict]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "attachments.json").write_text(
        json.dumps({"media": [], "inventory": entries}), encoding="utf-8"
    )
    return directory


def test_a_working_set_reports_the_tags_its_source_carried(tmp_path):
    ws = _inventory(
        tmp_path / "ws",
        [
            {"kind": "hashtag", "name": "#hub", "position": 10, "anchored": True},
            {"kind": "hashtag", "name": "#old", "position": None, "anchored": False},
            {"kind": "image"},
        ],
    )
    assert tags.in_working_set(ws) == ["#hub"]


def test_an_older_working_set_lists_a_tag_as_other(tmp_path):
    ws = _inventory(
        tmp_path / "ws",
        [{"kind": "other", "title": "#hub",
          "uti": "com.apple.notes.inlinetextattachment.hashtag"}],
    )
    assert tags.in_working_set(ws) == ["#hub"]


def test_a_plain_html_file_has_no_inventory(tmp_path):
    assert tags.in_working_set(tmp_path) == []


def test_phrase():
    assert tags.phrase(["#a"]) == "#a"
    assert tags.phrase(["#a", "#b"]) == "#a and #b"
    assert tags.phrase(["#a", "#b", "#c"]) == "#a, #b and #c"
