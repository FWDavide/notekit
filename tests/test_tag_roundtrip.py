"""A working set carries tags, and the marker body round trips to the same text.

The property `edit` rests on: read a note, change nothing, write it back, and
the note holds the same text and the same tags. The live tests prove that end to
end. These prove the pure half of it without Notes: each tag's `<br>` becomes a
placeholder, the placeholder survives the image round trip, each placeholder
becomes a marker, and turning every marker back into U+FFFC gives exactly the
text the note had, offset for offset.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from notekit import decompose, protobuf, snapshot, tags
from notekit import write_tags as wtags
from notekit.db import Note
from notekit.oracle import measure
from notekit.protobuf import OBJECT_REPLACEMENT
from tests.blob import Att, body_blob, tag, tag_row

HUB = "11111111-1111-1111-1111-111111111111"
PRJ = "22222222-2222-2222-2222-222222222222"
PNG = "77777777-7777-7777-7777-777777777777"
B64 = "iVBORw0KGgo="

RAW = (
    "<h1>Hub 🔱</h1>\n<div><br></div>\n"
    "<div>Type: <br>  </div>\n"
    f'<div><img src="data:image/png;base64,{B64}"><br></div>\n'
    "<ul>\n<li>item <br> x<br></li>\n</ul>\n"
)
SEGMENTS = (
    "Hub 🔱\n\nType: ", tag(HUB), "  \n", Att(PNG, "public.png"), "\nitem ",
    tag(PRJ), " x\n",
)


def found_tags():
    blob = body_blob(*SEGMENTS)
    text = protobuf.note_text(blob)
    runs = protobuf.attachment_runs(blob)
    by_id = {r.identifier: r.start for r in runs}
    return blob, text, runs, [
        tags.Tag("#hub", HUB, by_id[HUB]),
        tags.Tag("#prj", PRJ, by_id[PRJ]),
    ]


def test_read_places_each_tag_where_its_br_was():
    _, text, runs, found = found_tags()
    placed = tags.place(RAW, text, runs, {}, found)
    assert placed.failure is None
    assert placed.placed == {HUB, PRJ}
    assert '<div>Type: <img data-notekit-tag="#hub">  </div>' in placed.body
    assert '<li>item <img data-notekit-tag="#prj"> x<br></li>' in placed.body
    assert tags.placeholders_in(placed.body) == ["#hub", "#prj"]


def test_placeholders_survive_the_image_round_trip(tmp_path):
    _, text, runs, found = found_tags()
    placed = tags.place(RAW, text, runs, {}, found)
    out = decompose.write_working_set(tmp_path / "ws", placed.body, {}, [])
    assert out.media and 'data-notekit="0"' in out.body
    assert decompose.read_working_set(tmp_path / "ws") == placed.body


def test_markers_turn_back_into_exactly_the_original_text():
    """The no-op round trip, minus Notes: the text comes back offset for offset."""
    _, text, runs, found = found_tags()
    marked = tags.mark(tags.place(RAW, text, runs, {}, found).body)
    assert [name for _, name in marked.marks] == ["#hub", "#prj"]
    # What the note holds once the marked body is written: each tag's U+FFFC is
    # its marker. Both body paths were measured doing exactly this.
    units = text.encode("utf-16-le")
    for (marker, _), t in sorted(zip(marked.marks, found), key=lambda p: -p[1].position):
        units = units[: t.position * 2] + marker.encode("utf-16-le") + units[(t.position + 1) * 2 :]
    written = units.decode("utf-16-le")
    assert OBJECT_REPLACEMENT in written  # the image is still there
    assert wtags.expected_text(written, marked.marks) == text


def test_markers_are_unique_per_run_and_hold_no_tag_syntax():
    a = tags.mark('<img data-notekit-tag="#a"><img data-notekit-tag="#b">')
    b = tags.mark('<img data-notekit-tag="#a">')
    markers = [m for m, _ in a.marks]
    assert len(set(markers)) == 2
    assert markers[0] != b.marks[0][0]
    assert all(m.isalnum() for m in markers)


def test_a_body_that_does_not_align_places_nothing():
    _, text, runs, found = found_tags()
    placed = tags.place("<div>something else</div>", text, runs, {}, found)
    assert placed.placed == set()
    assert placed.failure
    assert "data-notekit-tag" not in placed.body


# ---- intent -------------------------------------------------------------


def _entries(*names_ids):
    return [{"kind": "hashtag", "name": n, "identifier": i, "anchored": True,
             "placed": True} for n, i in names_ids]


def test_intent_tells_kept_removed_and_added_apart():
    current = [tags.Tag("#hub", HUB, 10), tags.Tag("#prj", PRJ, 20)]
    body = '<img data-notekit-tag="#hub"> and <img data-notekit-tag="#new">'
    want = tags.intent(body, _entries(("#hub", HUB), ("#prj", PRJ)), current)
    assert want.refusals == []
    assert want.intended == ["#hub", "#new"]
    assert want.removed == ["#prj"]
    assert want.added == ["#new"]


def test_intent_compares_names_as_notes_does():
    current = [tags.Tag("#Hub", HUB, 10)]
    want = tags.intent('<img data-notekit-tag="#hub">', _entries(("#Hub", HUB)), current)
    assert want.removed == [] and want.added == []


def test_a_name_is_a_hash_and_no_space_comma_or_parenthesis():
    assert tags.valid_name("#hub") and tags.valid_name("#to_do")
    assert tags.valid_name("#nkpâté") and tags.valid_name("#nk日本")
    for bad in ("hub", "#", "#two words", "#a,b", "#a)", "##a", '#a"b'):
        assert not tags.valid_name(bad), bad


# ---- typing -------------------------------------------------------------


def test_the_terminator_retypes_what_follows_the_marker():
    assert wtags.strategy("a M b", "M") == ("M ", "space", "")
    assert wtags.strategy("a M\nb", "M") == ("M\n", "return", "")
    assert wtags.strategy("a (M) b", "M") == ("M", "space", "backspace")
    assert wtags.strategy("end M", "M") == ("M", "space", "backspace")
    assert wtags.strategy("M1M2", "M1") == ("M1", "space", "backspace")


# ---- verification ---------------------------------------------------------


def _oracle(*segments, rows):
    note = Note(pk=1, title="t", folder_pk=1, trashed=False, created=None,
                modified=None, attachments=list(rows))

    class S:
        def body_blob(self, pk):
            return body_blob(*segments)

    return measure(S(), note)


def test_a_removal_on_purpose_is_not_loss_and_an_accident_is():
    rows = [tag_row(1, 1, HUB, "#hub"), tag_row(2, 1, PRJ, "#prj")]
    before = _oracle("a ", tag(HUB), " b ", tag(PRJ), rows=rows)
    after = _oracle("a ", tag(HUB), " b ", rows=rows)
    assert before.regressions(after, intended_hashtags=["#hub"]) == []
    lost = before.regressions(after, intended_hashtags=["#hub", "#prj"])
    assert any("tags lost: ['#prj']" in r for r in lost)
    assert any("hashtags_in_body" in r for r in lost)


def test_a_removal_on_purpose_does_not_excuse_other_loss():
    rows = [tag_row(1, 1, HUB, "#hub"), tag_row(2, 1, PRJ, "#prj"),
            tag_row(3, 1, "33333333-3333-3333-3333-333333333333", "#x")]
    before = _oracle("a ", tag(HUB), " ", tag(PRJ), rows=rows)
    after = _oracle("a ", rows=rows)
    problems = before.regressions(after, intended_hashtags=["#hub"])
    assert any("tags lost: ['#hub']" in r for r in problems)


def test_a_retyped_tag_in_another_case_is_not_loss():
    before = _oracle("a ", tag(HUB), rows=[tag_row(1, 1, HUB, "#Hub")])
    after = _oracle("a ", tag(PRJ), rows=[tag_row(2, 1, PRJ, "#hub")])
    assert before.regressions(after) == []


# ---- rollback -------------------------------------------------------------


def _snapshot(tmp_path: Path, with_tags=True) -> Path:
    blob, text, runs, found = found_tags()
    snap = tmp_path / "20261125-120000-p1-edit"
    snap.mkdir()
    (snap / "body.html").write_text(RAW, encoding="utf-8")
    (snap / "note-text.txt").write_text(text, encoding="utf-8")
    (snap / "links.json").write_text("[]", encoding="utf-8")
    (snap / "meta.json").write_text(json.dumps({"id": "x", "pk": 1}), encoding="utf-8")
    if with_tags:
        (snap / "runs.json").write_text(
            json.dumps([asdict(r) for r in runs]), encoding="utf-8"
        )
        (snap / "tags.json").write_text(
            json.dumps({"tags": [asdict(t) for t in found], "urls": {}}),
            encoding="utf-8",
        )
    return snap


def test_a_rollback_body_carries_a_marker_for_every_tag(tmp_path):
    prepared = wtags.rollback_body(_snapshot(tmp_path))
    assert [name for _, name in prepared.marked.marks] == ["#hub", "#prj"]
    assert prepared.tags_unplaced == []
    for marker, _ in prepared.marked.marks:
        assert prepared.marked.body.count(marker) == 1
    assert prepared.snapshot_tags == ["#hub", "#prj"]


def test_a_snapshot_from_before_tags_were_recorded_restores_without_them(tmp_path):
    """Nothing to put back is reported as nothing, and the rollback still runs."""
    snap = _snapshot(tmp_path, with_tags=False)
    assert snapshot.load_tags(snap)[3] == []
    prepared = wtags.rollback_body(snap)
    assert prepared.marked.marks == []
    assert prepared.tags_unplaced == []


def test_a_tag_that_was_last_takes_back_the_newline_a_write_adds():
    """A body write ends the note with a newline even when it had none."""
    assert wtags.strategy("end M\n", "M", no_final_newline=True) == (
        "M\n", "space", "backspace"
    )
    assert wtags.strategy("end M\n", "M", no_final_newline=False) == (
        "M\n", "return", ""
    )
    # Only the final newline: one in the middle is the note's own.
    assert wtags.strategy("a M\nb\n", "M", no_final_newline=True) == (
        "M\n", "return", ""
    )
    assert wtags.expected_text("end M\n", [("M", "#x")], no_final_newline=True) == (
        "end " + OBJECT_REPLACEMENT
    )


# ---- runs of spaces -------------------------------------------------------

from notekit.reconstruct import PRE_WRAP, keep_space_runs  # noqa: E402


def test_a_run_of_spaces_inside_a_line_is_kept():
    body = "<div>Type: QZABC01ZQ  </div><div>two  spaces</div>"
    assert keep_space_runs(body) == (
        f"<div>Type: QZABC01ZQ{PRE_WRAP}  </span></div>"
        f"<div>two{PRE_WRAP}  </span>spaces</div>"
    )


def test_single_spaces_markup_and_source_formatting_are_left_alone():
    body = '<div>one space</div>\n  \n<div><a href="x  y">a b</a></div>'
    assert keep_space_runs(body) == body


def test_a_run_inside_inline_markup_is_kept_too():
    body = "<li><b>bold  run</b></li>"
    assert keep_space_runs(body) == f"<li><b>bold{PRE_WRAP}  </span>run</b></li>"


def test_a_run_split_across_spans_is_kept():
    """Notes writes a tag's neighbouring spaces in two spans, one space each."""
    body = '<div><span>plain </span><span> line</span></div>'
    assert keep_space_runs(body) == (
        f'<div><span>plain{PRE_WRAP} </span></span><span>{PRE_WRAP} </span>line</span></div>'
    )


def test_a_break_or_an_image_ends_a_run():
    for middle in ("<br>", '<img data-notekit-tag="#x">'):
        body = f"<div>a {middle} b</div>"
        assert keep_space_runs(body) == body
