"""What a write does with a tagged note, decided before anything is written.

"Before" is the property under test. A refusal that comes after the snapshot is
still safe, but one that comes after the conversion or the first keystroke is
not, and the tag a paste edit once lost was lost by a check that ran after
the write. So each
command here is run with `--apply` against a fake store, with every step that
writes or drives the UI replaced by a tripwire. A refusal must come back without
reaching any of them, and an edit that is allowed must reach the snapshot first.

`edit` puts tags back, natively by default or typed when asked, so it takes a
tagged note when its working set can carry the tags. `append`, `rename`, `copy`
and `create` from a working set still refuse: none of them has been run live with
tags, and a path is only opened once it has. The typed route's own checks are
tested here with `--tags typed`; the native default is pinned in test_native.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from notekit import cli, ids, ops, osa, snapshot, tags
from notekit import write_headless as whl
from notekit import write_paste as wpaste
from notekit import write_tags as wtags
from notekit.classify import Path as WritePath
from notekit.classify import Risk, classify
from notekit.db import Note
from tests.blob import body_blob, chip_row, tag, tag_row

HUB = "11111111-1111-1111-1111-111111111111"
PRJ = "22222222-2222-2222-2222-222222222222"
STORE_UUID = "62A047C0-0000-0000-0000-000000000000"
BODY = "<div><h1>Hub</h1></div><div>Type: <br>  and <br></div>"
PLACED = (
    '<div><h1>Hub</h1></div><div>Type: <img data-notekit-tag="#hub">  and '
    '<img data-notekit-tag="#prj"></div>'
)


class FakeStore:
    def __init__(self):
        self.note = Note(
            pk=7,
            title="Hub",
            folder_pk=2,
            trashed=False,
            created=None,
            modified=None,
            attachments=[tag_row(10, 7, HUB, "#hub"), tag_row(11, 7, PRJ, "#prj")],
        )
        self.blob = body_blob("Hub\nType: ", tag(HUB), "  and ", tag(PRJ))

    def __call__(self, *a, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def note_by_pk(self, pk):
        return self.note if pk == self.note.pk else None

    def note_identifier(self, pk):
        return "d3681cae-0000-0000-0000-000000000000"

    def body_blob(self, pk):
        return self.blob if pk == self.note.pk else None

    def live_notes(self):
        return [self.note]

    def folders(self):
        return {}

    def folder_path(self, folders, pk):
        return "Sandbox"


class Tripwire(AssertionError):
    pass


def tripwire(name):
    def fire(*a, **k):
        raise Tripwire(f"{name} was reached")

    return fire


def working_set(directory: Path, body: str, entries: list[dict]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "body.html").write_text(body, encoding="utf-8")
    (directory / "attachments.json").write_text(
        json.dumps({"media": [], "inventory": entries}), encoding="utf-8"
    )
    return directory


def entry(name, identifier, position, placed=True):
    return {"kind": "hashtag", "name": name, "identifier": identifier,
            "position": position, "anchored": True, "placed": placed}


GOOD = [entry("#hub", HUB, 10), entry("#prj", PRJ, 18)]


@pytest.fixture
def harness(monkeypatch, tmp_path):
    store = FakeStore()
    monkeypatch.setattr(cli, "Store", store)
    monkeypatch.setattr(
        ids, "resolve", lambda s, q: ids.NoteRef(pk=7, store_uuid=STORE_UUID)
    )
    monkeypatch.setattr(
        ops,
        "resolve_folder",
        lambda s, q: ops.FolderRef(pk=2, name="Sandbox", path="Sandbox"),
    )

    def dump_body(note_id, out_path, timeout=0):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(BODY, encoding="utf-8")
        return out_path

    monkeypatch.setattr(osa, "dump_body", dump_body)
    monkeypatch.setattr(osa, "is_genuinely_empty", lambda note_id: False)
    monkeypatch.setattr(wpaste, "bridge_available", lambda: True)

    # Everything that writes, converts or drives the UI.
    monkeypatch.setattr(snapshot, "take", tripwire("snapshot.take"))
    monkeypatch.setattr(whl, "apply_write", tripwire("apply_write"))
    monkeypatch.setattr(wpaste, "convert_html_string", tripwire("conversion"))
    monkeypatch.setattr(wpaste, "convert", tripwire("conversion"))
    monkeypatch.setattr(wpaste, "paste_into", tripwire("paste_into"))
    monkeypatch.setattr(wpaste, "show", tripwire("show"))
    monkeypatch.setattr(wtags, "type_tags", tripwire("type_tags"))
    monkeypatch.setattr(wtags, "open_note", tripwire("open_note"))
    monkeypatch.setattr(wtags, "preflight", lambda uuid, text: None)
    monkeypatch.setenv(tags.SWITCH, "1")
    # Reads and changes which app is in front, which a unit test must not.
    monkeypatch.setattr(wtags, "screen_handed_back", contextlib.nullcontext)
    monkeypatch.setattr(wtags, "frontmost_app", tripwire("frontmost_app"))
    monkeypatch.setattr(ops, "create", tripwire("ops.create"))
    monkeypatch.setattr(ops, "trash", tripwire("ops.trash"))
    monkeypatch.setattr(osa, "run", tripwire("osa.run"))

    ws = working_set(tmp_path / "ws", PLACED, GOOD)
    addition = tmp_path / "addition.html"
    addition.write_text("<div>more</div>", encoding="utf-8")
    return ws, addition, tmp_path


#: Typing is no longer the default, so its own checks ask for it by name.
TYPED = ["--tags", "typed"]


def run(capsys, *argv) -> tuple[int, str]:
    code = cli.main(list(argv))
    return code, capsys.readouterr().out


# ---- still refused ------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["append", "--path", "headless", "p7", "--from", "{addition}", "--apply"],
        ["rename", "--path", "headless", "p7", "--title", "New title", "--apply"],
        ["copy", "p7", "--to", "Sandbox", "--apply"],
        ["copy", "p7", "--to", "Sandbox", "--apply", "--allow-link-loss"],
        ["create", "--folder", "Sandbox", "--from", "{ws}", "--path", "paste",
         "--apply"],
        ["create", "--path", "headless", "--folder", "Sandbox", "--from", "{ws}/body.html", "--apply"],
    ],
    ids=lambda argv: " ".join(a for a in argv if not a.startswith("{")),
)
def test_writes_not_yet_run_live_with_tags_refuse_first(harness, capsys, argv):
    ws, addition, _ = harness
    argv = [a.format(ws=ws, addition=addition) for a in argv]
    code, out = run(capsys, *argv)
    assert code == 2
    assert "REFUSED" in out
    assert "#hub and #prj" in out


def test_create_from_an_untagged_working_set_is_not_refused(harness, tmp_path):
    """The control: the refusal is about tags, not about working sets."""
    ws = working_set(tmp_path / "plain", "<div>Plain</div>", [])
    with pytest.raises(Tripwire, match="ops.create"):
        cli.main(["create", "--path", "headless", "--folder", "Sandbox", "--from", str(ws / "body.html"),
                  "--apply"])


# ---- edit refuses what it cannot carry ----------------------------------

PATHS = [[], ["--path", "paste"]]


@pytest.mark.parametrize("path", PATHS, ids=["headless", "paste"])
def test_edit_refuses_tags_the_read_could_not_place(harness, capsys, path, tmp_path):
    ws = working_set(
        tmp_path / "unplaced", BODY,
        [entry("#hub", HUB, 10, placed=False), entry("#prj", PRJ, 18, placed=False)],
    )
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *path)
    assert code == 2
    assert "could not place 2 tag(s), #hub and #prj" in out


@pytest.mark.parametrize("path", PATHS, ids=["headless", "paste"])
def test_edit_refuses_a_working_set_older_than_the_note(harness, capsys, path, tmp_path):
    """The note gained #prj after the read; writing would drop it unseen."""
    ws = working_set(
        tmp_path / "stale",
        '<div><h1>Hub</h1></div><div>Type: <img data-notekit-tag="#hub">  and <br></div>',
        [entry("#hub", HUB, 10)],
    )
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *path)
    assert code == 2
    assert "does not know about, #prj" in out


def test_edit_refuses_a_placeholder_that_is_not_a_tag(harness, capsys, tmp_path):
    ws = working_set(
        tmp_path / "bad",
        PLACED.replace('"#prj"', '"#two words"'),
        GOOD,
    )
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply")
    assert code == 2
    assert "do not hold a tag name" in out


def test_edit_refuses_when_the_bridge_is_missing(harness, capsys, monkeypatch):
    ws, _, _ = harness
    monkeypatch.setattr(wpaste, "bridge_available", lambda: False)
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *TYPED)
    assert code == 2
    assert "notekit-bridge helper is not installed" in out


# ---- edit takes what it can carry -----------------------------------------


def test_the_dry_run_says_which_tags_are_kept(harness, capsys):
    ws, _, _ = harness
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws))
    assert code == 0
    assert "keeping #hub and #prj" in out
    assert "dry run" in out


def test_the_dry_run_names_a_removal_on_purpose(harness, capsys, tmp_path):
    ws = working_set(
        tmp_path / "removed",
        PLACED.replace('<img data-notekit-tag="#prj">', ""),
        GOOD,
    )
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws))
    assert code == 0
    assert "removing #prj on purpose" in out


WRITERS = [TYPED, []]


@pytest.fixture
def writer_ready(monkeypatch):
    """The native helper's preflight passes; nothing past it is reachable."""
    from notekit import write_native as wn

    monkeypatch.setattr(wn, "preflight", lambda: [])
    monkeypatch.setattr(wn, "run", tripwire("the native helper"))


@pytest.mark.parametrize("writer", WRITERS, ids=["typed", "native"])
def test_an_applied_headless_edit_snapshots_before_anything_else(
    harness, writer_ready, writer
):
    ws, _, _ = harness
    with pytest.raises(Tripwire, match="snapshot.take"):
        cli.main(["edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *writer])


@pytest.mark.parametrize("writer", WRITERS, ids=["typed", "native"])
def test_an_applied_paste_edit_snapshots_before_anything_else(
    harness, writer_ready, monkeypatch, writer
):
    ws, _, _ = harness
    monkeypatch.setattr(
        wpaste, "convert_html_string",
        lambda html, scratch: {"length": 10, "attachments": 0,
                               "attachments_with_bytes": 0, "links": 0,
                               "table_cells": 0},
    )
    with pytest.raises(Tripwire, match="snapshot.take"):
        cli.main(["edit", "p7", "--from", str(ws), "--apply", "--path", "paste",
                  *writer])


def test_the_body_written_carries_markers_not_placeholders(harness, monkeypatch):
    """Whatever goes to the note must hold a marker per tag and no placeholder."""
    ws, _, _ = harness
    seen = {}
    monkeypatch.setattr(snapshot, "take", lambda store, pk, label: Path("/tmp/x"))

    def capture(note_id, body, scratch):
        seen["body"] = body
        raise Tripwire("apply_write")

    monkeypatch.setattr(whl, "apply_write", capture)
    with pytest.raises(Tripwire, match="apply_write"):
        cli.main(["edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *TYPED])
    assert "data-notekit-tag" not in seen["body"]
    assert len(tags.PLACEHOLDER.findall(seen["body"])) == 0
    assert seen["body"].count("QZ") == 2


# ---- classification ---------------------------------------------------


def _note(*attachments) -> Note:
    return Note(pk=1, title="Hub", folder_pk=2, trashed=False, created=None,
                modified=None, attachments=list(attachments))


def test_a_tag_only_note_is_not_plain():
    """It used to be, and so went headless with nothing to put the tag back."""
    cls = classify(_note(tag_row(10, 1, HUB, "#hub")))
    assert cls.primary is Risk.TAGGED
    assert cls.path is WritePath.HEADLESS
    assert cls.counts["hashtags"] == 1


def test_a_tagged_note_with_chips_goes_headless_and_stays_tagged():
    """Chips and tags are both put back natively, so text alone goes headless."""
    cls = classify(_note(
        tag_row(10, 1, HUB, "#hub"),
        chip_row(12, 1, "44444444-4444-4444-4444-444444444444",
                 "5A3C7E21-9B0D-4F6A-8C2E-1D4B6F8A0C3E"),
    ))
    assert cls.primary is Risk.LINKED
    assert cls.path is WritePath.HEADLESS
    assert Risk.TAGGED in cls.risks


def test_plan_write_refuses_tags_unless_the_caller_types_them():
    store = FakeStore()
    plain = whl.plan_write(store, store.note, PLACED)
    handled = whl.plan_write(store, store.note, PLACED, tags_handled=True)
    assert any("#hub and #prj" in r for r in plain.refusals)
    assert handled.allowed


def test_a_note_that_cannot_be_put_on_screen_is_refused_before_the_snapshot(
    harness, capsys, monkeypatch
):
    """Typing comes after the write, so its preconditions are proved before it."""
    ws, _, _ = harness

    def unreachable(uuid, text):
        raise wtags.TagWriteError("no Accessibility permission", False)

    monkeypatch.setattr(wtags, "preflight", unreachable)
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *TYPED)
    assert code == 2
    assert "could not be put on screen" in out
    assert "Nothing was written" in out


def test_with_typing_switched_off_asking_for_it_refuses_before_anything(
    harness, capsys, monkeypatch
):
    """Off until the live test passes on the hardened bridge, and says so."""
    ws, _, _ = harness
    monkeypatch.delenv(tags.SWITCH)
    for path in ([], ["--path", "paste"]):
        code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply",
                        *path, *TYPED)
        assert code == 2
        assert "#hub and #prj" in out
        assert tags.SWITCH in out
        assert "Leave out `--finish` to write them natively" in out


def test_plan_write_keeps_a_run_of_spaces_on_an_untagged_write():
    """A set body collapses two spaces to one; every write now wraps the run."""
    store = FakeStore()
    plan = whl.plan_write(store, store.note, "<div>Hub</div><div>Type:  plain</div>",
                          tags_handled=True)
    assert 'Type:<span style="white-space: pre-wrap">  </span>plain' in plan.body
