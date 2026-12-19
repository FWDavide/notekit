"""Native text writes: the pure half, with no helper and no Notes.

The copy tests prove the helper's half on a store copy. These prove what is
planned: which runs an HTML fragment becomes, what an append adds and where,
what its inverse takes away, and which differences the check reports.
"""

from __future__ import annotations

import pytest

from notekit import native_text as nt
from notekit import protobuf


def test_blocks_become_lines_and_links_become_runs():
    runs = nt.runs_from_html(
        '<div>one</div>\n<div>see <a href="https://example.com">this &amp; that</a>'
        "  ok</div><div><br></div><div>last</div>"
    )
    assert [(r.text, r.link) for r in runs] == [
        ("one\nsee ", None),
        ("this & that", "https://example.com"),
        ("  ok\n\nlast", None),
    ]


@pytest.mark.parametrize("fragment", ["<b>bold</b>", "<h1>Head</h1>", "<ul><li>x</li></ul>",
                                      '<img src="x.png">'])
def test_formatting_is_refused_rather_than_dropped(fragment):
    with pytest.raises(nt.NativeTextError, match="text and links only"):
        nt.runs_from_html(fragment)


def test_an_append_ends_the_last_paragraph_in_its_own_style():
    plan = nt.plan_append("Title\nbody", [], [nt.Run("new"), nt.Run("link", "https://x.y")])
    assert plan.after_text == "Title\nbody\nnewlink"
    assert plan.ops[0]["runs"][0] == {"text": "\n", "style": "before"}
    assert plan.ops[0]["at"] == 10 and plan.ops[0]["length"] == 0
    assert plan.new_ranges == [(10, 18)]
    assert plan.links_after == [(14, 4, "https://x.y")]
    assert plan.inverse == [{"op": "replace", "at": 10, "length": 8,
                             "old": "\nnewlink", "runs": []}]


def test_a_note_ending_in_a_new_line_needs_no_separator():
    plan = nt.plan_append("Title\n", [], [nt.Run("new")])
    assert plan.after_text == "Title\nnew"
    assert plan.ops[0]["runs"] == [{"text": "new"}]


def test_offsets_count_utf16_units():
    plan = nt.plan_append("Hi \U0001F600", [protobuf.Link(0, 2, "https://a.b")],
                          [nt.Run("x", "https://c.d")])
    assert plan.ops[0]["at"] == 5
    assert plan.links_after == [(0, 2, "https://a.b"), (6, 1, "https://c.d")]
    assert plan.added == "\nx"


def test_styles_outside_the_new_ranges_are_compared_in_order():
    assert nt._kept([b"a", b"b", b"n", b"n", b"c"], [(2, 4)]) == [b"a", b"b", b"c"]


def test_a_link_split_by_timestamps_is_one_link():
    links = [protobuf.Link(0, 3, "u"), protobuf.Link(3, 2, "u"), protobuf.Link(6, 1, "v")]
    assert nt._merged_links(links) == [(0, 5, "u"), (6, 1, "v")]


def test_a_paragraph_with_two_styles_or_none_is_found():
    a, b = b"A", b"B"
    assert nt.mixed_paragraphs("ab\ncd", [a, a, a, b, b]) == []
    assert nt.mixed_paragraphs("ab\ncd", [a, b, b, b, b]) == [0]
    assert nt.mixed_paragraphs("ab\ncd", [a, a, a, b, b""]) == [3]


class _FakeStore:
    blob = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def body_blob(self, pk):
        return _FakeStore.blob


def _undo_with(monkeypatch, now_blob, before_text, after_text):
    """Run _undo with the store holding now_blob; return its lines and the
    inverse ops it sent to the helper, if any."""
    from notekit import write_native

    sent = []
    _FakeStore.blob = now_blob
    monkeypatch.setattr(nt, "Store", _FakeStore)
    monkeypatch.setattr(protobuf, "note_text", lambda b: before_text if b != b"saved"
                        else after_text)
    monkeypatch.setattr(write_native, "apply", lambda *a: sent.append(a) or {})
    monkeypatch.setattr(nt, "_settled", lambda pk, text, settle: (_ for _ in ()).throw(
        RuntimeError("settled")))
    plan = nt.Plan(before_text=before_text, after_text=after_text, ops=[],
                   inverse=[{"op": "todo", "at": 0, "length": 0, "done": False, "was": True}],
                   new_ranges=[], old_ranges=[], inverse_plan=None)
    try:
        lines = nt._undo(1, "U", "R", plan, b"before", None, 0)
    except RuntimeError:
        lines = None
    return lines, sent


def test_a_saved_edit_that_changed_no_text_is_undone_not_called_unchanged(monkeypatch):
    """Seen live: a restyle-only edit whose check failed was left in
    place and reported as never made, because its text had not changed."""
    lines, sent = _undo_with(monkeypatch, b"saved", "T\nx", "T\nx")
    assert sent, lines  # the inverse went to the helper


def test_an_edit_never_saved_is_reported_unchanged(monkeypatch):
    lines, sent = _undo_with(monkeypatch, b"before", "T\nx", "T\nx")
    assert lines == ["rolled back: the note was never changed"] and not sent


def test_a_style_changed_outside_the_edit_is_named_by_line_and_field():
    body = protobuf._encode_field(1, 0, 3)
    heading = protobuf._encode_field(1, 0, 1)
    text = "T\nab\ncd"
    old = [body] * 2 + [body] * 3 + [body] * 2
    new = [body] * 2 + [body] * 3 + [heading] * 2
    where = nt._style_change(text, nt._kept_at(len(new), [])[5], old[5], new[5])
    assert where == "line 3, its type"


def test_a_natural_direction_notes_resolves_is_not_a_change_but_a_flip_is():
    body = protobuf._encode_field(1, 0, 3)
    natural = body
    ltr = body + protobuf._encode_field(3, 0, 1)
    rtl = body + protobuf._encode_field(3, 0, 2)
    old, new = [natural, ltr], [ltr, ltr]
    nt._resolved_directions(old, new)
    assert old == new
    old, new = [ltr], [rtl]
    nt._resolved_directions(old, new)
    assert old != new
    old, new = [ltr], [natural]
    nt._resolved_directions(old, new)
    assert old != new
