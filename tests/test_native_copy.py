"""The real native helper, on a copy of the store. No UI, nothing live written.

Opt-in, because it reads the live store, read-only through SQLite's `.backup`, to
make the copy, and it needs the helper built:

    NOTEKIT_COPY_TESTS=1 uv run pytest tests/test_native_copy.py

It picks a note on the copy with two words that each occur once, replaces both
with tags in one save, and checks the result with notekit's own decoder: the text
exactly as planned, the tags named where the helper said, the replica invariant
intact. Then the refusals: a stale text hash and a target that occurs twice must
each change nothing.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest

from notekit import protobuf, tags
from notekit import write_native as wn
from notekit.db import Store
from notekit.oracle import measure

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    os.environ.get("NOTEKIT_COPY_TESTS") != "1" or not wn.available(),
    reason="set NOTEKIT_COPY_TESTS=1 and build the helper to run against a store copy",
)


@pytest.fixture(scope="module")
def copy(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("store")
    subprocess.run([str(ROOT / "tests/copy-store.sh"), str(out)], check=True,
                   capture_output=True)
    return out


def state(copy: Path, pk: int):
    with Store(copy / "NoteStore.sqlite") as store:
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk)
        return protobuf.note_text(blob), measure(store, note), tags.located(store, note), blob


@pytest.fixture(scope="module")
def subject(copy):
    """A note with two distinct words that each occur exactly once, and a third twice."""
    with Store(copy / "NoteStore.sqlite") as store:
        for note in store.live_notes():
            blob = store.body_blob(note.pk)
            if not blob:
                continue
            text = protobuf.note_text(blob)
            words = re.findall(r"\b[A-Za-z]{8,}\b", text)
            once = [w for w in dict.fromkeys(words) if text.count(w) == 1]
            twice = [w for w in dict.fromkeys(words) if text.count(w) == 2]
            if len(once) >= 2 and twice:
                return note.pk, store.note_identifier(note.pk).upper(), once[:2], twice[0]
    pytest.skip("no note on the copy has the words this test needs")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_a_stale_hash_changes_nothing(copy, subject):
    pk, note, (w1, _), _ = subject
    before, _, _, _ = state(copy, pk)
    with pytest.raises(wn.NativeError, match="planned against"):
        wn.finish(note, str(uuid.uuid4()).upper(), "0" * 64, [("#nkx", w1)], store_dir=copy)
    assert state(copy, pk)[0] == before


def test_a_target_found_twice_changes_nothing(copy, subject):
    pk, note, _, twice = subject
    before, _, _, _ = state(copy, pk)
    with pytest.raises(wn.NativeError, match="exactly once"):
        wn.finish(note, str(uuid.uuid4()).upper(), sha(before), [("#nkx", twice)], store_dir=copy)
    assert state(copy, pk)[0] == before


def test_two_tags_in_one_save_come_out_exactly_as_planned(copy, subject):
    pk, note, (w1, w2), _ = subject
    before, oracle_before, _, _ = state(copy, pk)
    rid = str(uuid.uuid4()).upper()
    result = wn.finish(
        note, rid, sha(before), [("#nkcopyone", w1), ("#nkcopytwo", w2)], store_dir=copy
    )
    after, oracle_after, found, blob = state(copy, pk)
    obj = protobuf.OBJECT_REPLACEMENT
    assert after == before.replace(w1, obj).replace(w2, obj)
    assert result.sha256 == oracle_after.text_sha256
    assert {"#nkcopyone", "#nkcopytwo"} <= set(oracle_after.hashtags)
    names = {t.name: t.position for t in found}
    units = after.encode("utf-16-le")
    for name in ("#nkcopyone", "#nkcopytwo"):
        at = names[name]
        assert units[at * 2 : at * 2 + 2].decode("utf-16-le") == obj
    assert oracle_before.regressions(
        oracle_after, intended_hashtags=oracle_before.hashtags + ["#nkcopyone", "#nkcopytwo"]
    ) == []
    assert protobuf.replica_violations(blob) == []
    assert protobuf.replica_clock(blob, rid) is not None
    assert result.needs_push


# ---- View As sizes ---------------------------

import sqlite3  # noqa: E402

from notekit import sizes  # noqa: E402


def located(copy: Path, pk: int):
    with Store(copy / "NoteStore.sqlite") as store:
        return sizes.located(store.note_by_pk(pk), store.body_blob(pk))


def upload_flag(copy: Path, identifier: str):
    conn = sqlite3.connect(f"file:{copy / 'NoteStore.sqlite'}?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT ZNEEDSTOSAVEUSERSPECIFICRECORD FROM ZICCLOUDSYNCINGOBJECT"
            " WHERE UPPER(ZIDENTIFIER) = ?", (identifier.upper(),)).fetchone()[0]
    finally:
        conn.close()


@pytest.fixture(scope="module")
def pictured(copy):
    """Notes with an image that has no size of its own, and a unique word each."""
    found = []
    with Store(copy / "NoteStore.sqlite") as store:
        for note in store.live_notes():
            blob = store.body_blob(note.pk)
            if not blob:
                continue
            free = [s for s in sizes.located(note, blob) if s.kind == "image" and s.own is None]
            text = protobuf.note_text(blob)
            words = [w for w in dict.fromkeys(re.findall(r"\b[A-Za-z]{8,}\b", text))
                     if text.count(w) == 1]
            if not (free and words):
                continue
            uuid_ = store.note_identifier(note.pk).upper()
            # The helper refuses shared and locked notes; its own check says which.
            probe = wn.run("describe", {"note": uuid_, "replica": str(uuid.uuid4()).upper(),
                                        "store_dir": str(copy)})
            if probe.get("ok"):
                found.append((note.pk, uuid_, free, words[0]))
    if len(found) < 3:
        pytest.skip("the copy has too few notes with an unsized image and a unique word")
    return found


def test_a_size_set_natively_is_the_only_change(copy, pictured):
    pk, note, free, _ = pictured[0]
    text, oracle_before, _, _ = state(copy, pk)
    before = located(copy, pk)
    target = free[0].identifier
    result = wn.finish(note, str(uuid.uuid4()).upper(), sha(text), [], [(target, "small")],
                       store_dir=copy)
    assert result.sized == [(target, "small")]
    after = located(copy, pk)
    assert [(s.identifier, s.size, s.own) for s in after] == [
        (s.identifier, "small", "small") if s.identifier == target else (s.identifier, s.size, s.own)
        for s in before
    ]
    assert state(copy, pk)[0] == text
    assert upload_flag(copy, target)


def test_an_image_of_another_note_changes_nothing(copy, pictured):
    pk, note, _, _ = pictured[1]
    other = pictured[2][2][0].identifier
    text = state(copy, pk)[0]
    with pytest.raises(wn.NativeError, match="not in this note"):
        wn.finish(note, str(uuid.uuid4()).upper(), sha(text), [], [(other, "small")],
                  store_dir=copy)
    assert next(s for s in located(copy, pictured[2][0]) if s.identifier == other).own is None


def test_medium_is_refused_before_the_helper_runs(copy, pictured):
    pk, note, free, _ = pictured[1]
    with pytest.raises(wn.NativeError, match="only large and small"):
        wn.finish(note, str(uuid.uuid4()).upper(), sha(state(copy, pk)[0]), [],
                  [(free[0].identifier, "medium")], store_dir=copy)


def test_a_tag_and_a_size_go_in_one_save(copy, pictured):
    pk, note, free, word = pictured[1]
    text = state(copy, pk)[0]
    rid = str(uuid.uuid4()).upper()
    result = wn.finish(note, rid, sha(text), [("#nkcopysize", word)],
                       [(free[0].identifier, "small")], store_dir=copy)
    after, oracle_after, _, blob = state(copy, pk)
    assert after == text.replace(word, protobuf.OBJECT_REPLACEMENT)
    assert "#nkcopysize" in oracle_after.hashtags
    assert result.sized == [(free[0].identifier, "small")]
    assert next(s for s in located(copy, pk) if s.identifier == free[0].identifier).size == "small"
    assert protobuf.replica_violations(blob) == []


def test_reviving_a_tag_the_note_does_not_hold_changes_nothing(copy, subject):
    pk, note, _, _ = subject
    before = state(copy, pk)
    with pytest.raises(wn.NativeError, match="holds no live|not one"):
        wn.revive_tags(note, str(uuid.uuid4()).upper(), ["#nkneverthere"], store_dir=copy)
    after = state(copy, pk)
    assert after[0] == before[0] and after[3] == before[3]


# ---- note-link chips ------------------------------

#: Columns that differ between any two attachments by nature: identity, time,
#: who wrote it and the cloud bookkeeping of a row not yet uploaded.
VOLATILE = {
    "Z_PK", "Z_OPT", "ZIDENTIFIER", "ZCREATIONDATE", "ZCREATIONDATE1", "ZCREATIONDATE2",
    "ZCREATIONDATE3", "ZMODIFICATIONDATE", "ZMODIFICATIONDATE1", "ZCLOUDSTATE",
    "ZSERVERRECORDDATA", "ZSERVERSHAREDATA", "ZNEEDSINITIALFETCHFROMCLOUD",
    "ZNEEDSTOBEFETCHEDFROMCLOUD", "ZNEEDSTOSAVEUSERSPECIFICRECORD", "ZZONEOWNERNAME",
    "ZUSERSPECIFICSERVERRECORDDATA", "ZREPLICAIDTONOTESVERSIONDATA", "ZMINIMUMSUPPORTEDNOTESVERSION",
    "ZNOTE", "ZNOTE1", "ZPARENTATTACHMENT", "ZCREATORDEVICEIDENTIFIER", "ZLASTVIEWEDTIMESTAMP",
}


def chip_rows(copy: Path) -> dict[str, dict]:
    """Every live note-link chip row on the copy, by identifier."""
    with Store(copy / "NoteStore.sqlite") as store:
        rows = store.conn.execute(
            """SELECT o.* FROM ZICCLOUDSYNCINGOBJECT o
                 JOIN Z_PRIMARYKEY e ON e.Z_ENT = o.Z_ENT AND e.Z_NAME = 'ICInlineAttachment'
                WHERE o.ZTYPEUTI1 = 'com.apple.notes.inlinetextattachment.link'
                  AND IFNULL(o.ZMARKEDFORDELETION, 0) = 0"""
        ).fetchall()
    return {r["ZIDENTIFIER"]: dict(r) for r in rows}


def once_now(copy: Path, pk: int) -> str:
    """A word that occurs exactly once in the note as it is now."""
    text, _, _, _ = state(copy, pk)
    words = re.findall(r"\b[A-Za-z]{6,}\b", text)
    once = [w for w in dict.fromkeys(words) if text.count(w) == 1]
    if not once:
        pytest.skip("no word left that occurs once")
    return once[-1]


def test_a_note_link_chip_matches_one_notes_made(copy, subject):
    """N19: the factory's chip against a chip Notes made, column for column."""
    pk, note, _, _ = subject
    w2 = once_now(copy, pk)
    existing = chip_rows(copy)
    if not existing:
        pytest.skip("the copy has no note-link chip to compare with")
    model = next(iter(existing.values()))
    with Store(copy / "NoteStore.sqlite") as store:
        to_pk = next(n.pk for n in store.live_notes()
                     if n.pk != pk and store.note_identifier(n.pk))
        target = store.note_identifier(to_pk).upper()
        to_title = store.note_by_pk(to_pk).title
    before, _, _, _ = state(copy, pk)
    done = wn.finish(note, str(uuid.uuid4()).upper(), sha(before), [], store_dir=copy,
                     links=[(target, w2)])
    assert done.linked == [target]
    after, measured, _, blob = state(copy, pk)
    assert after == before.replace(w2, protobuf.OBJECT_REPLACEMENT)
    assert target.lower() in [t.lower() for t in measured.note_link_targets]
    assert not protobuf.replica_violations(blob)
    new = {k: v for k, v in chip_rows(copy).items() if k not in existing}
    assert len(new) == 1
    row = next(iter(new.values()))
    differ = {c for c in row if c not in VOLATILE and row[c] != model[c]
              and not (row[c] is None and model[c] is None)}
    # What a chip carries of its own: the title it shows and the note it opens.
    assert row["ZALTTEXT"] == to_title
    assert target.lower() in (row["ZTOKENCONTENTIDENTIFIER"] or "").lower()
    assert differ <= {"ZALTTEXT", "ZTOKENCONTENTIDENTIFIER", "ZDISPLAYTEXT"}, sorted(
        (c, row[c], model[c]) for c in differ
        if c not in {"ZALTTEXT", "ZTOKENCONTENTIDENTIFIER", "ZDISPLAYTEXT"})


def test_a_link_to_a_note_that_does_not_exist_changes_nothing(copy, subject):
    pk, note, _, _ = subject
    w1 = once_now(copy, pk)
    before, _, _, _ = state(copy, pk)
    with pytest.raises(wn.NativeError, match="no live note"):
        wn.finish(note, str(uuid.uuid4()).upper(), sha(before), [], store_dir=copy,
                  links=[(str(uuid.uuid4()), w1)])
    assert state(copy, pk)[0] == before


# ---- native text edits ----------------------------

from notekit import native_text as nt  # noqa: E402


@pytest.fixture(scope="module")
def rich(copy):
    """A note holding an attachment, a link and more than one paragraph style."""
    with Store(copy / "NoteStore.sqlite") as store:
        for note in store.live_notes():
            blob = store.body_blob(note.pk)
            if not blob:
                continue
            styles = set(protobuf.paragraph_styles(blob))
            if (protobuf.attachment_runs(blob) and protobuf.links(blob) and len(styles) > 2
                    and not any(s.startswith(b"\x08\x67") for s in styles)):
                return note.pk, store.note_identifier(note.pk).upper()
    pytest.skip("no note on the copy holds an attachment, a link and several styles")


def blob_and_oracle(copy, pk):
    with Store(copy / "NoteStore.sqlite") as store:
        return store.body_blob(pk), measure(store, store.note_by_pk(pk))


def test_an_append_with_a_link_comes_out_exactly_as_planned_and_undoes(copy, rich):
    pk, note = rich
    before_blob, before = blob_and_oracle(copy, pk)
    text = protobuf.note_text(before_blob)
    runs = nt.runs_from_html('<div>nk appended <a href="https://example.com/nk">a link</a></div>'
                             "<div>and a second line</div>")
    plan = nt.plan_append(text, protobuf.links(before_blob), runs)
    rid = str(uuid.uuid4()).upper()
    result = wn.apply(note, rid, nt.sha256(text), nt.sha256(plan.after_text), plan.ops,
                      store_dir=copy)
    after_blob, after = blob_and_oracle(copy, pk)
    assert result["applied"] == 1
    assert nt.check(plan, before_blob, after_blob, before, after) == []
    assert protobuf.replica_clock(after_blob, rid) is not None

    wn.apply(note, rid, nt.sha256(plan.after_text), nt.sha256(text), plan.inverse,
             store_dir=copy)
    back_blob, back = blob_and_oracle(copy, pk)
    assert protobuf.note_text(back_blob) == text
    assert protobuf.paragraph_styles(back_blob) == protobuf.paragraph_styles(before_blob)
    assert nt._merged_links(protobuf.links(back_blob)) == nt._merged_links(
        protobuf.links(before_blob))
    assert before.regressions(back) == []
    assert protobuf.replica_violations(back_blob) == []


def test_an_edit_over_an_attachment_changes_nothing(copy, rich):
    pk, note = rich
    blob, _ = blob_and_oracle(copy, pk)
    text = protobuf.note_text(blob)
    at = protobuf.attachment_runs(blob)[0].start
    op = {"op": "replace", "at": at, "length": 1, "old": protobuf.OBJECT_REPLACEMENT,
          "runs": [{"text": "x"}]}
    with pytest.raises(wn.NativeError, match="attachment"):
        wn.apply(note, str(uuid.uuid4()).upper(), nt.sha256(text), nt.sha256(text), [op],
                 store_dir=copy)
    assert blob_and_oracle(copy, pk)[0] == blob


def test_old_text_not_as_planned_changes_nothing(copy, rich):
    pk, note = rich
    blob, _ = blob_and_oracle(copy, pk)
    text = protobuf.note_text(blob)
    op = {"op": "replace", "at": 0, "length": 2, "old": "\u2603\u2603", "runs": []}
    with pytest.raises(wn.NativeError, match="not the text planned"):
        wn.apply(note, str(uuid.uuid4()).upper(), nt.sha256(text), nt.sha256(text[2:]), [op],
                 store_dir=copy)
    assert blob_and_oracle(copy, pk)[0] == blob


def test_a_result_other_than_planned_is_not_saved(copy, rich):
    pk, note = rich
    blob, _ = blob_and_oracle(copy, pk)
    text = protobuf.note_text(blob)
    plan = nt.plan_append(text, protobuf.links(blob), [nt.Run("nk")])
    with pytest.raises(wn.NativeError, match="not the text planned"):
        wn.apply(note, str(uuid.uuid4()).upper(), nt.sha256(text), "0" * 64, plan.ops,
                 store_dir=copy)
    assert blob_and_oracle(copy, pk)[0] == blob


def test_a_link_set_and_cleared_touches_nothing_else(copy, subject):
    pk, note, _, _ = subject
    w1 = once_now(copy, pk)
    blob, before = blob_and_oracle(copy, pk)
    text = protobuf.note_text(blob)
    units = text.encode("utf-16-le")
    at = units.find(w1.encode("utf-16-le")) // 2
    n = nt.utf16_len(w1)
    rid = str(uuid.uuid4()).upper()
    wn.apply(note, rid, nt.sha256(text), nt.sha256(text),
             [{"op": "link", "at": at, "length": n, "url": "https://example.com/w"}],
             store_dir=copy)
    linked_blob, _ = blob_and_oracle(copy, pk)
    assert protobuf.note_text(linked_blob) == text
    assert (at, n, "https://example.com/w") in nt._merged_links(protobuf.links(linked_blob))
    assert protobuf.paragraph_styles(linked_blob) == protobuf.paragraph_styles(blob)
    wn.apply(note, rid, nt.sha256(text), nt.sha256(text),
             [{"op": "link", "at": at, "length": n, "url": None}], store_dir=copy)
    back_blob, back = blob_and_oracle(copy, pk)
    assert nt._merged_links(protobuf.links(back_blob)) == nt._merged_links(protobuf.links(blob))
    assert before.regressions(back) == []


def test_two_appends_in_a_row_leave_every_paragraph_styled_and_its_own(copy, rich):
    """Seen live: an append left its text without a paragraph style, and
    the next edit's fixup then gave it one, a change outside that edit."""
    pk, note = rich
    rid = str(uuid.uuid4()).upper()
    for n in (1, 2):
        before_blob, before = blob_and_oracle(copy, pk)
        text = protobuf.note_text(before_blob)
        runs = nt.runs_from_html(f'<div>nk {n} <a href="https://example.com/{n}">x</a></div>'
                                 f"<div>line two of {n}</div>")
        plan = nt.plan_append(text, protobuf.links(before_blob), runs)
        wn.apply(note, rid, nt.sha256(text), nt.sha256(plan.after_text), plan.ops,
                 store_dir=copy)
        after_blob, after = blob_and_oracle(copy, pk)
        assert nt.check(plan, before_blob, after_blob, before, after) == []
        styles = protobuf.paragraph_styles(after_blob)
        start, end = plan.new_ranges[0]
        assert all(styles[start:end]), "every new character has a paragraph style"
        assert styles[start] == styles[start - 1], "the new line ends the old paragraph"
        assert nt.mixed_paragraphs(protobuf.note_text(after_blob), styles) == []


from notekit import native_ws as ws  # noqa: E402


def title_and_snippet(copy: Path, pk: int) -> tuple[str, str]:
    import sqlite3

    con = sqlite3.connect(f"file:{copy / 'NoteStore.sqlite'}?mode=ro", uri=True)
    try:
        return con.execute("SELECT ZTITLE1, ZSNIPPET FROM ZICCLOUDSYNCINGOBJECT WHERE Z_PK=?",
                           (pk,)).fetchone()
    finally:
        con.close()


def test_an_edit_through_note_txt_comes_out_exactly_as_planned_and_undoes(copy, rich):
    """The title line, a body line and a link edited from note.txt."""
    pk, note = rich
    before_blob, before = blob_and_oracle(copy, pk)
    state = ws.note_state(before_blob)
    source = ws.render(state)
    lines = source.split("\n")
    lines[0] = lines[0] + " nk edited"
    body = next(i for i in range(1, len(lines)) if lines[i].strip()
                and ws.OPEN not in lines[i] and "[" not in lines[i])
    lines[body] = "nk " + lines[body] + " [nk link](https://example.com/nk)"
    lines.insert(body + 1, "a new nk paragraph")
    parsed = ws.parse("\n".join(lines))
    plan = ws.plan_edit(state, parsed)
    rid = str(uuid.uuid4()).upper()
    wn.apply(note, rid, nt.sha256(state.text), nt.sha256(plan.after_text), plan.ops,
             store_dir=copy)
    after_blob, after = blob_and_oracle(copy, pk)
    assert nt.check(plan, before_blob, after_blob, before, after) == []
    assert nt.mixed_paragraphs(plan.after_text, protobuf.paragraph_styles(after_blob)) == []
    title, _snippet = title_and_snippet(copy, pk)
    assert title.endswith(" nk edited"), title

    wn.apply(note, rid, nt.sha256(plan.after_text), nt.sha256(state.text), plan.inverse,
             store_dir=copy)
    back_blob, back = blob_and_oracle(copy, pk)
    assert protobuf.note_text(back_blob) == state.text
    assert protobuf.paragraph_styles(back_blob) == protobuf.paragraph_styles(before_blob)
    assert nt._merged_links(protobuf.links(back_blob)) == nt._merged_links(
        protobuf.links(before_blob))
    assert before.regressions(back) == []
    assert not title_and_snippet(copy, pk)[0].endswith(" nk edited")


@pytest.fixture(scope="module")
def checklist(copy):
    """A note with at least three items not ticked and one ticked."""
    with Store(copy / "NoteStore.sqlite") as store:
        for note in store.live_notes():
            blob = store.body_blob(note.pk)
            if not blob:
                continue
            try:
                state = ws.note_state(blob)
                ws.render(state)
            except ws.FormatError:
                continue
            c = state.checks
            if c and c.count(False) >= 3 and c.count(True) >= 1:
                return note.pk, store.note_identifier(note.pk).upper()
    pytest.skip("no note on the copy has three open checklist items and a ticked one")


def test_checklist_items_tick_untick_edit_add_and_delete_then_undo(copy, checklist):
    """Through note.txt, in one save, and back again."""
    pk, note = checklist
    before_blob, before = blob_and_oracle(copy, pk)
    state = ws.note_state(before_blob)
    source = ws.render(state)
    assert ws.parse(source).checks == state.checks
    lines = source.split("\n")
    open_items = [i for i, ln in enumerate(lines) if ln.startswith(ws.UNTICKED)]
    done_item = next(i for i, ln in enumerate(lines) if ln.startswith(ws.TICKED))
    first, second, last = open_items[0], open_items[1], open_items[-1]
    lines[first] = ws.TICKED + lines[first][len(ws.UNTICKED):]
    lines[done_item] = ws.UNTICKED + lines[done_item][len(ws.TICKED):]
    lines[second] = lines[second] + " nk"
    if ws.OPEN not in lines[last] and last not in (first, second):
        del lines[last]
    lines.insert(first + 1, ws.UNTICKED + "nk new item")
    lines.append(ws.TICKED + "nk done item")
    parsed = ws.parse("\n".join(lines))
    plan = ws.plan_edit(state, parsed)
    assert any(op["op"] == "todo" for op in plan.ops)
    rid = str(uuid.uuid4()).upper()
    wn.apply(note, rid, nt.sha256(state.text), nt.sha256(plan.after_text), plan.ops,
             store_dir=copy)
    after_blob, after = blob_and_oracle(copy, pk)
    assert nt.check(plan, before_blob, after_blob, before, after) == []
    styles = protobuf.paragraph_styles(after_blob)
    assert nt.mixed_paragraphs(plan.after_text, styles) == []
    assert ws.line_checks(plan.after_text, styles) == plan.checks_after
    # Every item, old or new, has its own todo identity.
    todos = [s for s in dict.fromkeys(styles) if protobuf.checklist_state(s) is not None]
    identities = [protobuf.without_done(s) for s in todos]
    assert len(set(identities)) == len(identities)

    wn.apply(note, rid, nt.sha256(plan.after_text), nt.sha256(state.text), plan.inverse,
             store_dir=copy)
    back_blob, back = blob_and_oracle(copy, pk)
    assert protobuf.note_text(back_blob) == state.text
    assert nt.check(plan.inverse_plan, after_blob, back_blob, before, back) == []
    assert ws.line_checks(state.text, protobuf.paragraph_styles(back_blob)) == state.checks


def _restylable(state: ws.Rendered, blob: bytes) -> tuple[list[int], list[int]]:
    """A note's body-text lines and its open items, by line, without tokens."""
    styles = protobuf.paragraph_styles(blob)
    units = ws._utf16_starts(state.text)
    lines = ws.render(state).split("\n")
    text_lines = state.text.split("\n")
    plain, items = [], []
    at = 0
    for i, ln in enumerate(lines):
        start, at = at, at + len(text_lines[i]) + 1
        if ws.OPEN in ln or not text_lines[i].strip() or "\ufffc" in text_lines[i]:
            continue
        if state.checks[i] is False:
            items.append(i)
        elif i > 0 and state.checks[i] is None:
            kind = next((v for f, w, v in protobuf._walk(styles[units[start]])
                         if f == 1 and w == 0), 3)
            if kind == 3:
                plain.append(i)
    return plain, items


@pytest.fixture(scope="module")
def restylable(copy):
    """A note with a body-text line and two open items."""
    with Store(copy / "NoteStore.sqlite") as store:
        for note in store.live_notes():
            blob = store.body_blob(note.pk)
            if not blob:
                continue
            try:
                state = ws.note_state(blob)
                ws.render(state)
            except ws.FormatError:
                continue
            if not state.checks or state.checks.count(False) < 2:
                continue
            plain, items = _restylable(state, blob)
            if plain and len(items) >= 2:
                return note.pk, store.note_identifier(note.pk).upper()
    pytest.skip("no note on the copy has a body line and two open items")


def test_lines_turned_into_items_and_back_then_undo(copy, restylable):
    """A plain line becomes a ticked item, an item a plain line, and
    a line both changes and is edited, through Notes' own setTextStyle."""
    pk, note = restylable
    before_blob, before = blob_and_oracle(copy, pk)
    state = ws.note_state(before_blob)
    plain, items = _restylable(state, before_blob)
    lines = ws.render(state).split("\n")
    lines[plain[0]] = ws.TICKED + lines[plain[0]]
    lines[items[0]] = lines[items[0]][len(ws.UNTICKED):]
    lines[items[1]] = lines[items[1]][len(ws.UNTICKED):] + " nk"
    parsed = ws.parse("\n".join(lines))
    plan = ws.plan_edit(state, parsed)
    assert sum(op["op"] == "restyle" for op in plan.ops) == 3
    rid = str(uuid.uuid4()).upper()
    wn.apply(note, rid, nt.sha256(state.text), nt.sha256(plan.after_text), plan.ops,
             store_dir=copy)
    after_blob, after = blob_and_oracle(copy, pk)
    assert nt.check(plan, before_blob, after_blob, before, after) == []
    styles = protobuf.paragraph_styles(after_blob)
    assert ws.line_checks(plan.after_text, styles) == plan.checks_after
    assert nt.mixed_paragraphs(plan.after_text, styles) == []

    wn.apply(note, rid, nt.sha256(plan.after_text), nt.sha256(state.text), plan.inverse,
             store_dir=copy)
    back_blob, back = blob_and_oracle(copy, pk)
    assert protobuf.note_text(back_blob) == state.text
    assert nt.check(plan.inverse_plan, after_blob, back_blob, before, back) == []
    assert ws.line_checks(state.text, protobuf.paragraph_styles(back_blob)) == state.checks


def test_a_note_created_natively_matches_the_plan_and_holds_only_notekits_replica(copy):
    """N20: Notes' own factory, with the text through the apply recipe."""
    import sqlite3

    con = sqlite3.connect(f"file:{copy / 'NoteStore.sqlite'}?mode=ro", uri=True)
    try:
        folder_pk, folder = con.execute(
            "SELECT Z_PK, ZIDENTIFIER FROM ZICCLOUDSYNCINGOBJECT WHERE ZFOLDERTYPE = 0 "
            "AND ZTITLE2 IS NOT NULL AND ZSMARTFOLDERQUERYJSON IS NULL "
            "AND COALESCE(ZMARKEDFORDELETION, 0) = 0 LIMIT 1").fetchone()
    finally:
        con.close()
    runs, text, checks = ws.create_runs(ws.parse(
        "nk created\na line with [a link](https://example.com/c)\n- [ ] one\n- [x] two"))
    rid = str(uuid.uuid4()).upper()
    out = wn.create(folder, [r.as_op() for r in runs], nt.sha256(text), rid, store_dir=copy)
    with Store(copy / "NoteStore.sqlite") as store:
        pk = store.conn.execute("SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT WHERE ZIDENTIFIER = ?",
                                (out["identifier"].upper(),)).fetchone()[0]
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk)
    styles = protobuf.paragraph_styles(blob)
    assert protobuf.note_text(blob) == text
    assert note.title == "nk created" and note.folder_pk == folder_pk
    assert styles[0].startswith(b"\x08\x00"), "the first line in the title style"
    assert protobuf.font_runs(blob) == [], "text at Notes' own sizes, as when typed"
    assert ws.line_checks(text, styles) == checks
    assert nt.mixed_paragraphs(text, styles) == []
    assert [lk.url for lk in protobuf.links(blob)] == ["https://example.com/c"]
    assert [r for r, _ in protobuf.replica_table(blob)] == [rid]
    assert protobuf.replica_violations(blob) == []
    assert out["needs_push"] is True


# ---- images --------------------------------------


def _png(path: Path, rgb=(200, 40, 40)) -> Path:
    """A small, valid PNG, written with the standard library."""
    import struct
    import zlib

    w = h = 16
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def _media_files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.glob("Accounts/*/Media/**/*") if p.is_file()}


LIVE = Path.home() / "Library/Group Containers/group.com.apple.notes"


def test_an_image_appended_natively_is_bound_kept_in_the_copy_and_undoes(copy, rich, tmp_path):
    """N14 as production code: the media file in the copy, none in the live
    container, the image on a line of its own, and back out, marked for
    deletion as Notes marks one, then put back by the same identifier."""
    pk, note = rich
    before_blob, before = blob_and_oracle(copy, pk)
    text = protobuf.note_text(before_blob)
    live_before, copy_before = _media_files(LIVE), _media_files(copy)
    image = _png(tmp_path / "nk.png")
    runs = [nt.Run("nk image below", style="body"), nt.Run("\n", style="body")]
    runs += nt.image_runs([str(image)])
    plan = nt.plan_append(text, protobuf.links(before_blob), runs)
    assert plan.images_added == 1
    rid = str(uuid.uuid4()).upper()
    out = wn.apply(note, rid, nt.sha256(text), nt.sha256(plan.after_text), plan.ops,
                   store_dir=copy)
    assert out["images_added"] == 1
    after_blob, after = blob_and_oracle(copy, pk)
    assert nt.check(plan, before_blob, after_blob, before, after) == []
    assert after.referenced_images == before.referenced_images + 1
    new = protobuf.attachment_runs(after_blob)[-1]
    assert new.uti == "public.png"
    assert plan.after_text.endswith(nt.OBJECT + "\n")
    assert new.start == nt.utf16_len(plan.after_text) - 2
    assert _media_files(LIVE) == live_before, "a media file landed in the live container"
    assert len(_media_files(copy) - copy_before) == 1
    assert protobuf.replica_violations(after_blob) == []

    # Out again: the undo names the image from the saved note.
    inverse = nt.with_detach(plan.inverse, after_blob)
    assert inverse[0]["detach"] == [new.identifier.upper()]
    out = wn.apply(note, rid, nt.sha256(plan.after_text), nt.sha256(text), inverse,
                   store_dir=copy)
    assert out["images_removed"] == 1
    back_blob, back = blob_and_oracle(copy, pk)
    assert protobuf.note_text(back_blob) == text
    assert back.referenced_images == before.referenced_images
    import sqlite3
    con = sqlite3.connect(f"file:{copy / 'NoteStore.sqlite'}?mode=ro", uri=True)
    try:
        marked = con.execute("SELECT ZMARKEDFORDELETION FROM ZICCLOUDSYNCINGOBJECT "
                             "WHERE ZIDENTIFIER = ?", (new.identifier.upper(),)).fetchone()
    finally:
        con.close()
    assert marked == (1,), "an image taken out is marked for deletion, as Notes marks it"

    # And back by its identifier: undeleted, not a new copy.
    redo = nt.plan_append(text, protobuf.links(back_blob),
                          [nt.Run(nt.OBJECT, style="body", attachment=new.identifier)])
    wn.apply(note, rid, nt.sha256(text), nt.sha256(redo.after_text), redo.ops, store_dir=copy)
    re_blob, re_after = blob_and_oracle(copy, pk)
    assert protobuf.attachment_runs(re_blob)[-1].identifier.upper() == new.identifier.upper()
    assert re_after.referenced_images == before.referenced_images + 1
    con = sqlite3.connect(f"file:{copy / 'NoteStore.sqlite'}?mode=ro", uri=True)
    try:
        marked = con.execute("SELECT ZMARKEDFORDELETION FROM ZICCLOUDSYNCINGOBJECT "
                             "WHERE ZIDENTIFIER = ?", (new.identifier.upper(),)).fetchone()
    finally:
        con.close()
    assert marked == (0,)


def test_a_file_that_is_not_an_image_is_refused_and_nothing_is_written(copy, rich, tmp_path):
    pk, note = rich
    before_blob, _ = blob_and_oracle(copy, pk)
    text = protobuf.note_text(before_blob)
    copy_before = _media_files(copy)
    bogus = tmp_path / "not.png"
    bogus.write_text("plain text with an image's name")
    plan = nt.plan_append(text, protobuf.links(before_blob), nt.image_runs([str(bogus)]))
    with pytest.raises(wn.NativeError, match="not an image"):
        wn.apply(note, str(uuid.uuid4()).upper(), nt.sha256(text), nt.sha256(plan.after_text),
                 plan.ops, store_dir=copy)
    assert blob_and_oracle(copy, pk)[0] == before_blob
    assert _media_files(copy) == copy_before


def test_an_image_write_that_fails_late_leaves_no_media_file(copy, rich, tmp_path):
    """The media file is written before the save: a refusal after it (here, a
    result other than planned) purges it."""
    pk, note = rich
    before_blob, _ = blob_and_oracle(copy, pk)
    text = protobuf.note_text(before_blob)
    copy_before = _media_files(copy)
    plan = nt.plan_append(text, protobuf.links(before_blob),
                          nt.image_runs([str(_png(tmp_path / "late.png", (1, 2, 3)))]))
    with pytest.raises(wn.NativeError, match="not the text planned"):
        wn.apply(note, str(uuid.uuid4()).upper(), nt.sha256(text), nt.sha256("something else"),
                 plan.ops, store_dir=copy)
    assert blob_and_oracle(copy, pk)[0] == before_blob
    assert _media_files(copy) == copy_before


@pytest.fixture(scope="module")
def with_an_image(copy):
    """A note note.txt can show, holding an image and some text after it,
    neither it nor its folder shared."""
    with Store(copy / "NoteStore.sqlite") as store:
        shared = {r[0] for r in store.conn.execute(
            "SELECT n.Z_PK FROM ZICCLOUDSYNCINGOBJECT n "
            "LEFT JOIN ZICCLOUDSYNCINGOBJECT f ON f.Z_PK = n.ZFOLDER "
            "WHERE n.ZSERVERSHAREDATA IS NOT NULL OR f.ZSERVERSHAREDATA IS NOT NULL")}
        for note in store.live_notes():
            if note.pk in shared:
                continue
            blob = store.body_blob(note.pk)
            if not blob:
                continue
            try:
                state = ws.note_state(blob)
                ws.render(state)
            except ws.FormatError:
                continue
            kinds = [a[3] for a in state.attachments]
            if kinds.count("image") >= 1 and len(state.text.split("\n")) > 3:
                return note.pk, store.note_identifier(note.pk).upper()
    pytest.skip("no note on the copy holds an image and note.txt can show it")


def test_an_image_token_deleted_and_a_new_one_added_then_undo(copy, with_an_image, tmp_path):
    """Images through note.txt, in one save, and back again: the
    image taken out comes back as the same attachment."""
    pk, note = with_an_image
    before_blob, before = blob_and_oracle(copy, pk)
    state = ws.note_state(before_blob)
    source = ws.render(state)
    first_image = next(n for n, a in enumerate(state.attachments, 1) if a[3] == "image")
    gone_ident = state.attachments[first_image - 1][1].upper()
    edited = re.sub(ws.OPEN + "image " + str(first_image) + r"(?: [^" + ws.CLOSE + "]*)?"
                    + ws.CLOSE, "", source, count=1)
    photo = _png(tmp_path / "token.png", (10, 200, 10))
    lines = edited.split("\n")
    lines[2:2] = ["nk new image below", f"{ws.OPEN}image + {photo}{ws.CLOSE}"]
    plan = ws.plan_edit(state, ws.parse("\n".join(lines)))
    assert plan.images_added == 1 and plan.images_removed == 1
    rid = str(uuid.uuid4()).upper()
    out = wn.apply(note, rid, nt.sha256(state.text), nt.sha256(plan.after_text), plan.ops,
                   store_dir=copy)
    assert out["images_added"] == 1 and out["images_removed"] == 1
    after_blob, after = blob_and_oracle(copy, pk)
    assert nt.check(plan, before_blob, after_blob, before, after) == []
    idents = [a.identifier.upper() for a in protobuf.attachment_runs(after_blob)]
    assert gone_ident not in idents
    assert after.referenced_images == before.referenced_images

    inverse = nt.with_detach(plan.inverse, after_blob)
    wn.apply(note, rid, nt.sha256(plan.after_text), nt.sha256(state.text), inverse,
             store_dir=copy)
    back_blob, back = blob_and_oracle(copy, pk)
    assert protobuf.note_text(back_blob) == state.text
    assert nt.check(plan.inverse_plan, after_blob, back_blob, after, back) == []
    assert [a.identifier.upper() for a in protobuf.attachment_runs(back_blob)] == \
        [a[1].upper() for a in state.attachments], "the same attachments, the same order"


def test_every_folder_and_note_finds_its_account(copy):
    """Seen live: a folder's account column had moved from
    ZACCOUNT3 to ZACCOUNT8, so create --path native found no account for any
    folder. The column is now read from the rows."""
    with Store(copy / "NoteStore.sqlite") as store:
        folders = [f for f in store.folders().values() if not f.smart]
        assert folders and all(f.account_pk is not None for f in folders)
        folder, account = wn.folder_identity(store, folders[0].pk)
        assert folder and account
        pk = store.conn.execute(
            "SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT WHERE ZTITLE1 IS NOT NULL LIMIT 1").fetchone()[0]
        assert wn.account_of(store, pk)
