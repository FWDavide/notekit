"""`read --format native` and `edit --path native`, against a fake store.

Every refusal must come back before the write: `native_text.write` and the
snapshot are tripwires, so reaching one fails the test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from notekit import cli, ids, native_text, native_ws, snapshot
from notekit.classify import classify
from notekit.db import Note
from tests.blob import body_blob, tag, tag_row

HUB = "11111111-1111-1111-1111-111111111111"
IDENT = "D3681CAE-0000-0000-0000-000000000000"


class FakeStore:
    def __init__(self, *parts):
        self.note = Note(pk=7, title="Hub", folder_pk=2, trashed=False, created=None,
                         modified=None, attachments=[tag_row(10, 7, HUB, "#hub")])
        self.blob = body_blob(*parts) if parts else body_blob("Hub\nType: ", tag(HUB), " ok")

    def __call__(self, *a, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def note_by_pk(self, pk):
        return self.note

    def note_identifier(self, pk):
        return IDENT.lower()

    def body_blob(self, pk):
        return self.blob


class Tripwire(AssertionError):
    pass


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(cli, "Store", fake)
    monkeypatch.setattr(ids, "resolve", lambda s, q: ids.NoteRef(pk=7, store_uuid="S"))
    monkeypatch.setattr(cli, "_native_facts", lambda ref, note: classify(note))

    def boom(*a, **k):
        raise Tripwire("reached a write")

    monkeypatch.setattr(native_text, "write", boom)
    monkeypatch.setattr(snapshot, "take", boom)
    return fake


def run(*argv) -> int:
    parser = cli.build_parser()
    args = parser.parse_args(list(argv))
    return args.func(args)


def read(tmp_path: Path) -> Path:
    out = tmp_path / "ws"
    assert run("read", "p7", "--format", "native", "--out", str(out)) == 0
    return out


def test_read_writes_note_txt_with_a_named_token(store, tmp_path):
    out = read(tmp_path)
    assert (out / "note.txt").read_text() == "Hub\nType: \u27e6tag 1 #hub\u27e7 ok"
    meta = json.loads((out / "meta.json").read_text())
    assert meta["format"] == native_ws.FORMAT and meta["identifier"] == IDENT
    assert meta["attachments"][0]["kind"] == "tag"


def test_an_unchanged_working_set_plans_nothing(store, tmp_path, capsys):
    out = read(tmp_path)
    assert run("edit", "p7", "--from", str(out), "--path", "native", "--apply") == 0
    assert "none" in capsys.readouterr().out


def test_a_dry_run_shows_the_title_change_and_writes_nothing(store, tmp_path, capsys):
    out = read(tmp_path)
    (out / "note.txt").write_text("Hub two\nType: \u27e6tag 1\u27e7 ok, more")
    assert run("edit", "p7", "--from", str(out), "--path", "native") == 0
    said = capsys.readouterr().out
    assert "'Hub' -> 'Hub two'" in said and "dry run" in said


@pytest.mark.parametrize("edited,why", [
    ("Hub\nType: ok", "once and in order"),
    ("Hub\nType: \u27e6tag 1\u27e7 \u27e6tag 1\u27e7", "once and in order"),
    ("Hub\nType: [ok", "never closed"),
])
def test_a_token_lost_or_bad_note_txt_is_refused_before_any_write(store, tmp_path, capsys,
                                                                  edited, why):
    out = read(tmp_path)
    (out / "note.txt").write_text(edited)
    assert run("edit", "p7", "--from", str(out), "--path", "native", "--apply") == 2
    assert why in capsys.readouterr().err


def test_a_note_changed_since_the_read_is_refused(store, tmp_path, capsys):
    out = read(tmp_path)
    store.blob = body_blob("Hub\nType: ", tag(HUB), " ok, changed in Notes")
    (out / "note.txt").write_text("Hub\nType: \u27e6tag 1\u27e7 mine")
    assert run("edit", "p7", "--from", str(out), "--path", "native", "--apply") == 2
    assert "changed since" in capsys.readouterr().err


def test_a_working_set_of_another_note_is_refused(store, tmp_path, capsys):
    out = read(tmp_path)
    meta = json.loads((out / "meta.json").read_text())
    meta["identifier"] = "00000000-0000-0000-0000-000000000000"
    (out / "meta.json").write_text(json.dumps(meta))
    assert run("edit", "p7", "--from", str(out), "--path", "native", "--apply") == 2
    assert "another note" in capsys.readouterr().err


def test_a_native_working_set_on_another_path_is_pointed_at_native(store, tmp_path, capsys):
    out = read(tmp_path)
    assert run("edit", "p7", "--from", str(out), "--path", "headless", "--apply") == 2
    assert "--path native" in capsys.readouterr().err


def test_an_allowed_edit_snapshots_first(store, tmp_path):
    out = read(tmp_path)
    (out / "note.txt").write_text("Hub\nType: \u27e6tag 1\u27e7 ok and more")
    with pytest.raises(Tripwire):
        run("edit", "p7", "--from", str(out), "--path", "native", "--apply")


def test_native_is_the_default_for_reading_and_every_write():
    parse = cli.build_parser().parse_args
    assert parse(["read", "p7", "--out", "x"]).format == "native"
    for argv in (["edit", "p7", "--from", "x"], ["append", "p7", "--from", "x"],
                 ["rename", "p7", "--title", "x"],
                 ["create", "--folder", "x", "--from", "x"]):
        assert parse(argv).path == "native"


def test_a_plain_read_then_edit_works_without_flags(store, tmp_path, capsys):
    out = tmp_path / "ws"
    assert run("read", "p7", "--out", str(out)) == 0
    assert run("edit", "p7", "--from", str(out)) == 0
    assert "none: note.txt holds the note as it is" in capsys.readouterr().out


def test_an_html_working_set_on_the_default_path_says_what_to_do(store, tmp_path, capsys):
    (tmp_path / "body.html").write_text("<div>Hub</div>")
    (tmp_path / "meta.json").write_text("{}")
    assert run("edit", "p7", "--from", str(tmp_path), "--apply") == 2
    said = capsys.readouterr().err
    assert "HTML working set" in said and "--path headless" in said


@pytest.mark.parametrize("name", ["note.html", "note.txt"])
def test_create_refuses_html_on_the_default_path(tmp_path, capsys, name):
    """Taken as note.txt, its tags would land in the note as text."""
    src = tmp_path / name
    src.write_text("<div>Shopping</div>")
    assert run("create", "--folder", "Sandbox", "--from", str(src), "--apply") == 2
    assert "is HTML" in capsys.readouterr().err


def test_a_native_rename_edits_only_the_first_line(store, capsys, monkeypatch):
    seen = {}

    def fake_write(args, ref, cls, plan, verb, done):
        seen["plan"] = plan
        return 0

    monkeypatch.setattr(cli, "_native_text_write", fake_write)
    assert run("rename", "p7", "--title", "Hub renamed", "--path", "native", "--apply") == 0
    plan = seen["plan"]
    assert plan.after_text == "Hub renamed\nType: \ufffc ok"
    assert all(op["at"] + op["length"] <= 3 for op in plan.ops)
    assert "'Hub' -> 'Hub renamed'" in capsys.readouterr().out


def test_a_native_rename_refuses_a_first_line_holding_an_attachment(monkeypatch, capsys):
    fake = FakeStore(tag(HUB), " Hub\nbody")
    monkeypatch.setattr(cli, "Store", fake)
    monkeypatch.setattr(ids, "resolve", lambda s, q: ids.NoteRef(pk=7, store_uuid="S"))
    assert run("rename", "p7", "--title", "New", "--path", "native", "--apply") == 2
    assert "attachment" in capsys.readouterr().err


def test_a_checklist_note_is_not_refused_on_the_native_path(store, tmp_path, monkeypatch, capsys):
    from notekit.classify import Risk

    class Cls:
        risks = {Risk.CHECKLIST}
        primary = Risk.CHECKLIST

    monkeypatch.setattr(cli, "_native_facts", lambda ref, note: Cls())
    out = read(tmp_path)
    (out / "note.txt").write_text("Hub\nType: \u27e6tag 1\u27e7 ok and more")
    with pytest.raises(Tripwire):
        run("edit", "p7", "--from", str(out), "--path", "native", "--apply")


def test_a_native_create_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    from notekit import ops

    class Folders:
        def __call__(self, *a, **k):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def live_notes(self):
            return []

    monkeypatch.setattr(cli, "Store", Folders())
    monkeypatch.setattr(ops, "resolve_folder",
                        lambda s, q: ops.FolderRef(pk=5, name="Sandbox", path="Sandbox"))

    def boom(*a, **k):
        raise Tripwire("reached a write")

    monkeypatch.setattr(native_text, "create", boom)
    src = tmp_path / "note.txt"
    src.write_text("Shopping\n- [ ] milk\n- [x] bread")
    assert run("create", "--folder", "Sandbox", "--from", str(src), "--path", "native") == 0
    said = capsys.readouterr().out
    assert "'Shopping'" in said and "2 checklist item(s), 1 ticked" in said and "dry run" in said
    with pytest.raises(Tripwire):
        run("create", "--folder", "Sandbox", "--from", str(src), "--path", "native", "--apply")


def test_doctor_native_reports_the_helper_build_and_replicas(monkeypatch, capsys, tmp_path):
    from notekit import replica, write_native

    monkeypatch.setattr(write_native, "available", lambda: True)
    monkeypatch.setattr(write_native, "run", lambda cmd, *a, **k: {
        "ok": True, "protocol": write_native.PROTOCOL, "entries": 44,
        "notes_shared": "4.13 (1)", "problems": []})
    monkeypatch.setattr(write_native, "macos_build", lambda: "99Z999")
    monkeypatch.setattr(write_native, "notes_running", lambda: True)
    monkeypatch.setattr(replica, "ROOT", tmp_path)
    monkeypatch.setattr(replica, "hardware_uuid", lambda: "H")
    assert cli._doctor_native() is False  # another macOS version is not ok
    said = capsys.readouterr().out
    assert "44 private selectors, all as expected" in said
    assert "99Z999, NOT supported: native writes run on macOS 27" in said
    assert "none yet" in said

    monkeypatch.setattr(write_native, "macos_build", lambda: "26C123")
    assert cli._doctor_native() is True  # any macOS 27 release is
    assert "26C123, supported (macOS 27); validated: 26A434, 26B131" in capsys.readouterr().out

    monkeypatch.setattr(write_native, "available", lambda: False)
    assert cli._doctor_native() is False
    assert "not installed" in capsys.readouterr().out


def test_an_image_append_plans_its_own_line_and_the_new_line_after(store, tmp_path, monkeypatch,
                                                                   capsys):
    seen = {}

    def fake_write(args, ref, cls, plan, verb, done):
        seen["plan"] = plan
        return 0

    monkeypatch.setattr(cli, "_native_text_write", fake_write)
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    addition = tmp_path / "add.html"
    addition.write_text("<div>see below</div>")
    assert run("append", "p7", "--from", str(addition), "--image", str(image),
               "--path", "native") == 0
    plan = seen["plan"]
    assert plan.after_text.endswith("\nsee below\n\ufffc\n")
    assert plan.images_added == 1
    runs = plan.ops[0]["runs"]
    assert [r for r in runs if "image" in r] == [
        {"text": "\ufffc", "style": "body", "image": str(image.resolve())}]
    assert "photo.png" in capsys.readouterr().out


def test_an_image_without_the_native_path_is_refused(store, tmp_path, capsys):
    image = tmp_path / "photo.png"
    image.write_bytes(b"x")
    assert run("append", "p7", "--image", str(image), "--path", "headless") == 2
    assert "native path" in capsys.readouterr().err


def test_a_new_image_token_is_read_from_the_working_set(store, tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_write(args, ref, cls, plan, verb, done):
        seen["plan"] = plan
        return 0

    monkeypatch.setattr(cli, "_native_text_write", fake_write)
    ws_dir = read(tmp_path)
    (ws_dir / "photo.png").write_bytes(b"\x89PNG")
    txt = ws_dir / "note.txt"
    txt.write_text(txt.read_text() + "\n\u27e6image + photo.png\u27e7")
    assert run("edit", "p7", "--from", str(ws_dir), "--path", "native") == 0
    plan = seen["plan"]
    runs = [r for o in plan.ops for r in o.get("runs", []) if r.get("image")]
    assert runs[0]["image"] == str((ws_dir / "photo.png").resolve())
    assert "1 added, 0 taken out" in capsys.readouterr().out


def test_a_tick_made_since_the_read_is_refused_not_undone(store, tmp_path, monkeypatch, capsys):
    out = read(tmp_path)
    real = native_ws.note_state

    def ticked(blob):
        s = real(blob)
        s.checks = [None, True]  # the second line ticked on the iPhone since the read
        return s

    monkeypatch.setattr(native_ws, "note_state", ticked)
    (out / "note.txt").write_text("Hub mine\nType: \u27e6tag 1\u27e7 ok")
    assert run("edit", "p7", "--from", str(out), "--path", "native", "--apply") == 2
    assert "changed since" in capsys.readouterr().err


def test_an_image_append_of_a_kind_notekit_does_not_count_is_refused(store, tmp_path, capsys):
    avif = tmp_path / "photo.avif"
    avif.write_bytes(b"x")
    assert run("append", "p7", "--image", str(avif), "--path", "native") == 2
    assert "not a PNG" in capsys.readouterr().err
