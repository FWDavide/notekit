"""The native working set and its planner, with no helper and no Notes.

note.txt must round trip a note exactly, and the planner must turn any edit
into operations the helper accepts, that give exactly the edited text, and
never touch an attachment. The helper's own rules for runs are replayed here,
so a plan it would refuse fails here first.
"""

from __future__ import annotations

import re

import pytest

from notekit import native_ws as ws
from notekit.protobuf import OBJECT_REPLACEMENT as OBJ


def state(text: str, links: dict[tuple[int, int], str] | None = None) -> ws.Rendered:
    urls = [None] * len(text)
    for (a, b), url in (links or {}).items():
        for i in range(a, b):
            urls[i] = url
    atts = [(n + 1, f"ID{n}", "public.png", "image") for n in range(text.count(OBJ))]
    return ws.Rendered(text, urls, atts)


def test_note_txt_round_trips_links_tokens_and_specials():
    s = state(f"Title [x] \\ {OBJ} ok\nsee here)\n", {(21, 25): "https://a.b/c(d)"})
    rendered = ws.render(s, {"ID0": "photo"})
    assert "\u27e6image 1 photo\u27e7" in rendered
    assert "\\[x\\] \\\\" in rendered
    assert "[here](https://a.b/c(d\\))" in rendered
    parsed = ws.parse(rendered)
    assert parsed.text == s.text and parsed.urls == s.urls and parsed.tokens == [1]


@pytest.mark.parametrize("bad", ["a [b", "a ]", "[b](c", "x \u27e6nope\u27e7", "x \u27e7",
                                 "[b](not a url)"])
def test_note_txt_that_does_not_parse_is_refused(bad):
    with pytest.raises(ws.FormatError):
        ws.parse(bad)


def helper_accepts(op: dict, text: str) -> bool:
    """The helper's checks on one replace, in Python, in UTF-16 units."""
    at, n = op["at"], op["length"]
    units = text.encode("utf-16-le")
    if OBJ in units[at * 2:(at + n) * 2].decode("utf-16-le", errors="replace"):
        return False
    if units[at * 2:(at + n) * 2].decode("utf-16-le") != op["old"]:
        return False
    text = units  # lengths below are in units
    length = len(units) // 2
    phase, ended = 0, False
    for run in op["runs"]:
        t, mode = run["text"], run.get("style", "body")
        if OBJ in t:
            return False
        if mode in ("body", "todo", "todo-done"):
            if phase == 2:
                return False
            phase = 1
            continue
        want = 2 if mode == "after" else (0 if phase == 0 else 2) if mode == "old" else 0
        has = {"before": at > 0, "old": n > 0, "after": at + n < length}[mode]
        nl = t.find("\n")
        if not has or want < phase or (want == 0 and ended) or (
                nl >= 0 and (want == 2 or nl != len(t) - 1)):
            return False
        phase = want
        ended = ended or (want == 0 and nl >= 0)
    return True


CASES = [
    ("Title\nbody", "Title\nbody more"),
    ("Title\nbody", "Title\nnew body"),
    ("Title\nbody", "Title\nbo dy"),
    ("Title\nbody\nend", "Title\nend"),
    ("Title\nbody\nend", "Title\nbody"),
    ("Title\nbody", "Title\nbody\nadded"),
    ("Title\nbody", "Title\nbody\nadded\nand more"),
    ("Title\nbody", "Title\nother"),
    ("Title\nbody", "Title\nother\nthird"),
    ("Title\nbody\n", "Title\nbody\nfilled"),
    ("", "a note"),
    ("Title\nab\ncd", "Title\nabcd"),
    ("Title\nabcd", "Title\nab\ncd"),
    ("Title\nbody", "New title\nbody"),
    ("Title\nbody", "Above\nTitle\nbody"),
    (f"Title\nsee {OBJ} here\nend", f"Title\nnow see {OBJ} there\nend!"),
    (f"Title\n{OBJ}\nend", f"Title\nbefore\n{OBJ}\nafter\nend"),
    (f"Title\nx{OBJ}y{OBJ}z", f"Title\nxx{OBJ}{OBJ}zz"),
    ("Title\nemoji \U0001F600 here", "Title\nemoji \U0001F600 there \U0001F600"),
    ("Title\n\n\nend", "Title\n\nend"),
    ("Title\n\n\nend", "Title\nmid\n\n\nend"),
]


@pytest.mark.parametrize("old,new", CASES)
def test_a_plan_gives_the_edited_text_with_operations_the_helper_accepts(old, new):
    plan = ws.plan_text(old, [None] * len(old), new, [None] * len(new))
    assert plan.after_text == new
    assert all(helper_accepts(op, old) for op in plan.ops if op["op"] == "replace")
    assert all(helper_accepts(op, new) for op in plan.inverse if op["op"] == "replace")


def test_a_note_left_alone_plans_nothing():
    old = f"Title\nsee {OBJ} [x]"
    assert ws.plan_text(old, [None] * len(old), old, [None] * len(old)).ops == []


def test_a_link_on_unchanged_text_is_a_link_operation():
    old = "Title\nsee this here"
    new_state = state(old, {(10, 14): "https://a.b"})
    plan = ws.plan_text(old, [None] * len(old), old, new_state.urls)
    assert plan.ops == [{"op": "link", "at": 10, "length": 4, "url": "https://a.b"}]
    back = ws.plan_text(old, new_state.urls, old, [None] * len(old))
    assert back.ops == [{"op": "link", "at": 10, "length": 4, "url": None}]


def test_new_text_carries_its_links():
    old = "Title\nbody"
    parsed = ws.parse("Title\nbody and [a link](https://a.b)")
    plan = ws.plan_text(old, [None] * len(old), parsed.text, parsed.urls)
    runs = plan.ops[0]["runs"]
    assert {"text": "a link", "link": "https://a.b", "style": "before"} in runs
    assert plan.links_after == [(15, 6, "https://a.b")]


def test_a_paragraph_edited_inside_keeps_its_style():
    plan = ws.plan_text("Title\nbody", [None] * 10, "Title\nbody more", [None] * 15)
    assert [r["style"] for r in plan.ops[0]["runs"]] == ["before"]
    plan = ws.plan_text("Title\nbody", [None] * 10, "Title\nnobody", [None] * 12)
    assert [r["style"] for r in plan.ops[0]["runs"]] == ["after"]


def test_every_token_must_stay_once_and_in_order():
    s = state(f"a {OBJ} b {OBJ}")
    for edited in ["a \u27e6image 2\u27e7 b \u27e6image 1\u27e7",
                   "a \u27e6image 1\u27e7 \u27e6image 1\u27e7 b \u27e6image 2\u27e7",
                   "a \u27e6image 1\u27e7 b \u27e6image 3\u27e7"]:
        with pytest.raises(ws.FormatError, match="once and in order"):
            ws.plan_edit(s, ws.parse(edited))


def test_only_an_images_token_may_go():
    s = state(f"a {OBJ} b {OBJ}")
    s.attachments[0] = (1, "TAG", "com.apple.notes.inlinetextattachment.hashtag", "tag")
    with pytest.raises(ws.FormatError, match="missing \u27e6tag 1\u27e7"):
        ws.plan_edit(s, ws.parse("a b \u27e6image 2\u27e7"))


def test_an_image_taken_out_is_named_and_comes_back_by_identifier():
    s = state(f"Title\n{OBJ}\nbody {OBJ} end")
    plan = ws.plan_edit(s, ws.parse("Title\nbody \u27e6image 2\u27e7 end"))
    assert plan.after_text == f"Title\nbody {OBJ} end"
    assert plan.images_removed == 1 and plan.images_added == 0
    (op,) = [o for o in plan.ops if o["op"] == "replace"]
    assert op["old"] == f"{OBJ}\n" and op["detach"] == ["ID0"]
    back = [r for o in plan.inverse for r in o.get("runs", []) if r.get("attachment")]
    assert back == [{"text": OBJ, "style": "body", "attachment": "ID0"}]
    assert plan.inverse_plan.images_added == 1


def test_a_new_image_token_is_a_run_of_its_own_and_ends_with_a_new_line(tmp_path):
    photo = tmp_path / "p.png"
    photo.write_bytes(b"x")
    s = state("Title\nbody")
    plan = ws.plan_edit(s, ws.parse(f"Title\nbody\n\u27e6image + {photo}\u27e7"))
    assert plan.after_text == f"Title\nbody\n{OBJ}\n"
    assert plan.images_added == 1
    runs = [r for o in plan.ops for r in o.get("runs", [])]
    assert {"text": OBJ, "style": "body", "image": str(photo.resolve())} in runs
    # The undo takes it out; which attachment it is, only the saved note says.
    (inv,) = [o for o in plan.inverse if OBJ in o.get("old", "")]
    assert "detach" not in inv


def test_a_new_image_must_be_on_a_line_of_its_own(tmp_path):
    photo = tmp_path / "p.png"
    photo.write_bytes(b"x")
    with pytest.raises(ws.FormatError, match="line of its own"):
        ws.plan_edit(state("Title\nab"), ws.parse(f"Title\na\u27e6image + {photo}\u27e7b"))
    plan = ws.plan_edit(state("Title\nab"), ws.parse(f"Title\n\u27e6image + {photo}\u27e7\nab"))
    runs = [r for o in plan.ops for r in o.get("runs", [])]
    assert {"text": OBJ, "style": "body", "image": str(photo.resolve())} in runs


def test_a_new_image_whose_file_is_missing_is_refused():
    with pytest.raises(ws.FormatError, match="does not exist"):
        ws.plan_edit(state("Title\nab"), ws.parse("Title\nab \u27e6image + /no/such.png\u27e7"))


def test_a_line_holding_an_attachment_is_never_deleted_whole():
    old = f"Title\n{OBJ}\nend"
    with pytest.raises(ws.FormatError):
        ws.plan_text(old, [None] * len(old), "Title\nend", [None] * 9)


def _random_checks(rng, lines):
    return [rng.choice([None, None, False, True]) for _ in lines]


def test_random_edits_plan_correctly():
    """Seeded: random notes and random edits of them, with links and tokens."""
    import random

    rng = random.Random(7)
    words = ["a", "bb", "ccc", "\U0001F600", "", " ", "  x", "y z"]
    for _ in range(400):
        lines = [rng.choice(words) + (OBJ if rng.random() < 0.2 else "") + rng.choice(words)
                 for _ in range(rng.randint(1, 6))]
        old = "\n".join(lines)
        new_lines = []
        for line in lines:
            r = rng.random()
            if r < 0.15 and OBJ not in line:
                continue  # delete the line
            if r < 0.4:
                line = line.replace(rng.choice(words) or "a", rng.choice(words), 1)
            new_lines.append(line)
            if rng.random() < 0.2:
                new_lines.append(rng.choice(words) * rng.randint(0, 2))
        new = "\n".join(new_lines)
        if old.count(OBJ) != new.count(OBJ):
            continue
        old_checks = _random_checks(rng, old.split("\n"))
        new_checks = _random_checks(rng, new.split("\n"))
        old_urls = [("u1" if rng.random() < 0.3 and c not in "\n" + OBJ else None) for c in old]
        new_urls = [("u2" if rng.random() < 0.3 and c not in "\n" + OBJ else None) for c in new]
        try:
            plan = ws.plan_text(old, old_urls, new, new_urls,
                                old_checks=old_checks, new_checks=new_checks)
        except ws.FormatError as exc:
            # Only the refusals a token, an empty last line or the title forces
            # are allowed.
            assert any(w in str(exc) for w in ("attachment", "empty last", "is the title")), (
                old, new, str(exc))
            continue
        assert plan.checks_after == new_checks
        assert plan.after_text == new
        styled = set()
        units = old.encode("utf-16-le")
        for op in plan.ops:
            if op["op"] == "replace":
                assert helper_accepts(op, old), (old, new, op)
            elif op["op"] in ("todo", "restyle"):
                at = op["at"]
                # One paragraph's start, inside the text, named once.
                assert at < len(units) // 2 and (at == 0 or units[at * 2 - 2:at * 2] == b"\n\x00")
                assert at not in styled
                styled.add(at)
        for op in plan.inverse:
            if op["op"] == "replace":
                assert helper_accepts(op, new), (new, old, op)


# ---- checklists ----------------------------------------


def checked(text: str, checks: list) -> ws.Rendered:
    return ws.Rendered(text, [None] * len(text), [], checks)


def test_checklist_lines_round_trip_and_plain_brackets_stay_escaped():
    s = checked("List\nbuy milk\neggs\n- [ ] not an item", [None, False, True, None])
    rendered = ws.render(s)
    assert rendered == "List\n- [ ] buy milk\n- [x] eggs\n- \\[ \\] not an item"
    parsed = ws.parse(rendered)
    assert parsed.text == s.text and parsed.checks == s.checks


def test_an_empty_item_parses():
    parsed = ws.parse("List\n- [ ]\n- [x] done")
    assert parsed.text == "List\n\ndone" and parsed.checks == [None, False, True]


def plan(old, old_checks, new, new_checks):
    return ws.plan_text(old, [None] * len(old), new, [None] * len(new),
                        old_checks=old_checks, new_checks=new_checks)


def test_ticking_an_item_is_one_todo_operation_and_its_inverse_unticks():
    p = plan("List\nmilk\neggs", [None, False, False], "List\nmilk\neggs", [None, True, False])
    assert p.ops == [{"op": "todo", "at": 5, "length": 0, "done": True, "was": False}]
    assert p.inverse == [{"op": "todo", "at": 5, "length": 0, "done": False, "was": True}]
    assert p.checks_after == [None, True, False]


def test_an_item_edited_and_ticked_keeps_its_own_style():
    p = plan("List\nmilk\neggs", [None, False, False],
             "List\nmilk and bread\neggs", [None, True, False])
    replace = [op for op in p.ops if op["op"] == "replace"]
    assert [r["style"] for r in replace[0]["runs"]] == ["before"]
    assert {"op": "todo", "at": 5, "length": 0, "done": True, "was": False} in p.ops


def test_a_new_item_comes_in_as_a_checklist_item():
    p = plan("List\nmilk", [None, False], "List\nmilk\nbread", [None, False, False])
    runs = p.ops[0]["runs"]
    assert runs[0] == {"text": "\n", "style": "before"}
    assert runs[1]["text"] == "bread" and runs[1]["style"] == "todo"
    p = plan("List\nmilk\nend", [None, False, None], "List\nmilk\nbread\nend",
             [None, False, True, None])
    assert p.ops[0]["runs"] == [{"text": "bread\n", "style": "todo-done"}]


def test_turning_a_line_into_an_item_and_back_is_a_restyle():
    p = plan("List\nmilk\neggs", [None, None, True], "List\nmilk\neggs", [None, True, None])
    assert {"op": "restyle", "at": 5, "length": 0, "style": "todo-done"} in p.ops
    assert {"op": "restyle", "at": 10, "length": 0, "style": "body"} in p.ops
    assert p.restyled_old == [(5, 10), (10, 14)] and p.restyled_new == p.restyled_old
    assert {"op": "restyle", "at": 5, "length": 0, "style": "body"} in p.inverse
    assert {"op": "restyle", "at": 10, "length": 0, "style": "todo-done"} in p.inverse


def test_a_line_restyled_and_edited_is_both():
    p = plan("List\nmilk", [None, None], "List\nmilk and eggs\n", [None, False, None])
    kinds = sorted(op["op"] for op in p.ops)
    assert kinds == ["replace", "restyle"]
    assert p.restyled_new == [(5, 19)]


def test_an_empty_last_line_cannot_be_restyled():
    with pytest.raises(ws.FormatError, match="empty last line"):
        plan("List\n", [None, None], "List\n", [None, False])


# ---- a new note (create --path native) -----------------------------------


def test_a_new_note_has_a_title_line_body_and_items():
    parsed = ws.parse("Shopping\nfor the [weekend](https://a.b)\n- [ ] milk\n- [x] bread")
    runs, text, checks = ws.create_runs(parsed)
    assert text == "Shopping\nfor the weekend\nmilk\nbread\n"
    assert checks == [None, None, False, True, None]
    assert runs[0].text == "Shopping\n" and runs[0].style == "title"
    assert [(r.text, r.style) for r in runs if r.link] == [("weekend", "body")]
    assert ("milk\n", "todo") in [(r.text, r.style) for r in runs]
    assert ("bread\n", "todo-done") in [(r.text, r.style) for r in runs]
    assert "".join(r.text for r in runs) == text


@pytest.mark.parametrize("source,why", [
    ("\nbody", "title, and it is empty"),
    ("- [ ] item\nbody", "cannot be a checklist item"),
    ("Title\n\u27e6image 1\u27e7", "attachment token"),
    ("Title\n\u27e6image + /tmp/x.png\u27e7", "attachment token"),
])
def test_a_new_note_is_refused_before_anything(source, why):
    with pytest.raises(ws.FormatError, match=why):
        ws.create_runs(ws.parse(source))


def _replay(text: str, ops: list[dict]) -> str:
    """The replace operations applied to a text, last first, in UTF-16 units."""
    units = text.encode("utf-16-le")
    for op in sorted((o for o in ops if o["op"] == "replace"), key=lambda o: -o["at"]):
        new = "".join(r["text"] for r in op["runs"]).encode("utf-16-le")
        units = units[:op["at"] * 2] + new + units[(op["at"] + op["length"]) * 2:]
    return units.decode("utf-16-le")


def test_random_image_edits_plan_correctly(tmp_path):
    """Seeded: images taken out and added at random, with text edits around."""
    import random

    photo = tmp_path / "p.png"
    photo.write_bytes(b"x")
    rng = random.Random(11)
    words = ["a", "bb", "ccc", "\U0001F600", "", "  x"]
    for _ in range(300):
        lines = ["Title"] + [rng.choice(words) + (OBJ if rng.random() < 0.4 else "")
                             + rng.choice(words) for _ in range(rng.randint(1, 5))]
        s = state("\n".join(lines))
        src = ws.render(s).split("\n")
        out = []
        for line in src:
            r = rng.random()
            if r < 0.2:
                line = re.sub("\u27e6image \\d+ ?[^\u27e7]*\u27e7", "", line, count=1)
            elif r < 0.45:
                line = line.replace("a", "zz", 1)
            out.append(line)
            if rng.random() < 0.15:
                out.append(f"\u27e6image + {photo}\u27e7")
        parsed = ws.parse("\n".join(out))
        try:
            plan = ws.plan_edit(s, parsed)
        except ws.FormatError as exc:
            assert "attachment" in str(exc) or "image" in str(exc), str(exc)
            assert "line of its own" not in str(exc), str(exc)
            continue
        assert _replay(s.text, plan.ops) == plan.after_text
        assert _replay(plan.after_text, plan.inverse) == s.text
        removed = sum(len(o.get("detach", [])) for o in plan.ops)
        assert removed == plan.images_removed == len(s.attachments) - len(parsed.tokens)
        images = [r for o in plan.ops for r in o.get("runs", []) if OBJ in r["text"]]
        assert all(r["text"] == OBJ and r.get("image") for r in images)
        assert len(images) == plan.images_added
        for op in plan.ops:
            if op["op"] == "replace":
                assert op["old"].count(OBJ) == len(op.get("detach", []))


def test_an_image_taken_out_that_leaves_its_line_empty_frees_that_line_s_style():
    s = state(f"Title\nab\n{OBJ}\ncd")
    plan = ws.plan_edit(s, ws.parse("Title\nab\n\ncd"))
    assert plan.after_text == "Title\nab\n\ncd"
    # The image's new line, at 10 before and 9 after, may take the style above.
    assert (10, 11) in plan.restyled_old and (9, 10) in plan.restyled_new
    assert ws._new_offset(plan.ops, 11) == 10


def test_an_emptied_last_line_keeps_its_own_paragraph_not_the_one_above():
    """Its new line joins the line it ends ("old"), which the restyle has just
    made an item with a todo of its own, not the item above it."""
    s = ws.Rendered("Title\nmilk\nzzz", [None] * 14, [], [None, False, None])
    p = ws.plan_edit(s, ws.parse("Title\n- [ ] milk\n- [ ] "))
    (rep,) = [o for o in p.ops if o["op"] == "replace"]
    assert rep["runs"] == [{"text": "\n", "style": "old"}]


@pytest.mark.parametrize("uti", ["public.heif", "com.compuserve.gif", "org.webmproject.webp",
                                 "public.png", "public.jpeg", "public.heic", "public.tiff"])
def test_every_kind_of_image_notekit_counts_can_be_taken_out(uti):
    assert ws._kind(uti) == "image"


def test_a_new_image_notekit_would_not_count_is_refused(tmp_path):
    bmp = tmp_path / "x.bmp"
    bmp.write_bytes(b"BM")
    with pytest.raises(ws.FormatError, match="not a PNG"):
        ws.plan_edit(state("Title\nab"), ws.parse(f"Title\nab\n\u27e6image + {bmp}\u27e7"))


def test_an_image_put_on_an_empty_line_frees_that_line_in_the_undo(tmp_path):
    photo = tmp_path / "p.png"
    photo.write_bytes(b"x")
    plan = ws.plan_edit(state("Title\nab\n\ncd"), ws.parse(f"Title\nab\n\u27e6image + {photo}\u27e7\ncd"))
    assert plan.after_text == f"Title\nab\n{OBJ}\ncd"
    # The undo takes the image out and leaves the line empty again.
    assert plan.inverse_plan.restyled_old == [(10, 11)]
    assert plan.inverse_plan.restyled_new == [(9, 10)]


def test_the_title_cannot_be_turned_into_an_item():
    with pytest.raises(ws.FormatError, match="title"):
        ws.plan_edit(state("Title\nab"), ws.parse("- [ ] Title\nab"))


def test_a_ticked_line_moved_by_a_deletion_above_is_ticked_not_rewritten():
    """Seen live: lines are matched by their text, so a line whose
    mark changed keeps its text, and only the lines really edited change."""
    old = "T\na plain line\nfirst item\nsecond item\nthird item\nthe end"
    s = ws.Rendered(old, [None] * len(old), [], [None, None, False, False, True, None])
    p = ws.plan_edit(s, ws.parse(
        "T\n- [x] first item\n- [ ] second item, edited\n- [ ] third item\n"
        "- [ ] fourth item\nthe end"))
    reps = [o for o in p.ops if o["op"] == "replace"]
    assert [o["old"] for o in reps] == ["a plain line\n", "", ""]
    assert sorted((o["done"], o["was"]) for o in p.ops if o["op"] == "todo") == [
        (False, True), (True, False)]
