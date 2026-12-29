"""The native tag path: its replica guards, and that nothing uses it unasked.

The native path's rules are tested here without Notes: one persisted replica
ID per Mac and account, rotated rather than reused when a note's table is behind
what notekit issued; one writer at a time; and the pin on who runs the helper.
A tagged edit goes native by default; an untagged edit, and an
edit that asks for typing, never runs it; and a native write that cannot run
refuses rather than falling back to typing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from notekit import cli, protobuf, replica, tags
from notekit import write_native as wn
from notekit import write_tags as wtags
from tests.blob import crdt_blob
from tests.test_tag_refusals import Tripwire, harness, run, tripwire  # noqa: F401

A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
NOTE = "AAAAAAAA-0000-0000-0000-000000000001"
ACCOUNT = "ACCOUNT-1"


# ---- the replica table --------------------------------------------------


def test_the_replica_table_reads_ids_and_clocks():
    blob = crdt_blob("hello", [(1, 0, 3), (2, 0, 2)], [(A, 3), (B, 2)])
    assert protobuf.replica_table(blob) == [(A.upper(), [3, 0]), (B.upper(), [2, 0])]
    assert protobuf.replica_clock(blob, B) == 2
    assert protobuf.replica_clock(blob, "33333333-3333-4333-8333-333333333333") is None
    assert protobuf.replica_violations(blob) == []


def test_an_id_issued_twice_breaks_the_invariant():
    blob = crdt_blob("hello", [(1, 0, 3), (1, 2, 2)], [(A, 4)])
    assert any("claimed twice" in p for p in protobuf.replica_violations(blob))


def test_a_clock_behind_what_it_issued_breaks_the_invariant():
    blob = crdt_blob("hello", [(1, 0, 5)], [(A, 3)])
    assert any("behind issued ID" in p for p in protobuf.replica_violations(blob))


# ---- the persisted replica ID -------------------------------------------


@pytest.fixture
def replicas(tmp_path):
    return replica.Replicas(root=tmp_path / "notekit", hardware="HW-1")


def test_the_first_write_makes_an_id_and_keeps_it(replicas):
    with replicas.locked():
        first, why = replicas.for_note(ACCOUNT, NOTE, None)
        again, _ = replicas.for_note(ACCOUNT, NOTE, None)
    assert why is None and first == again


def test_state_is_touched_only_under_the_lock(replicas):
    with pytest.raises(RuntimeError, match="under the lock"):
        replicas.for_note(ACCOUNT, NOTE, None)


def test_a_note_restored_behind_notekits_mark_rotates_the_id(replicas):
    with replicas.locked():
        rid, _ = replicas.for_note(ACCOUNT, NOTE, None)
        replicas.record(ACCOUNT, NOTE, crdt_blob("x", [(1, 0, 10)], [(rid, 10)]))
        same, why = replicas.for_note(ACCOUNT, NOTE, crdt_blob("x", [(1, 0, 10)], [(rid, 10)]))
        assert same == rid and why is None
        new, why = replicas.for_note(ACCOUNT, NOTE, crdt_blob("x", [(1, 0, 6)], [(rid, 6)]))
    assert new != rid
    assert "behind" in why


def test_a_note_that_lost_the_id_rotates_it(replicas):
    with replicas.locked():
        rid, _ = replicas.for_note(ACCOUNT, NOTE, None)
        replicas.record(ACCOUNT, NOTE, crdt_blob("x", [(1, 0, 4)], [(rid, 4)]))
        new, why = replicas.for_note(ACCOUNT, NOTE, crdt_blob("x", [(1, 0, 4)], [(A, 4)]))
    assert new != rid and "gone" in why


def test_a_retired_id_never_comes_back(replicas, monkeypatch):
    with replicas.locked():
        rid, _ = replicas.for_note(ACCOUNT, NOTE, None)
        replicas.record(ACCOUNT, NOTE, crdt_blob("x", [(1, 0, 4)], [(rid, 4)]))
    minted = iter([rid, rid, "44444444-4444-4444-8444-444444444444"])
    monkeypatch.setattr(replica.uuid, "uuid4", lambda: next(minted))
    with replicas.locked():
        new, _ = replicas.for_note(ACCOUNT, NOTE, crdt_blob("x", [], [(A, 1)]))
    assert new == "44444444-4444-4444-8444-444444444444"


def test_another_mac_gets_its_own_id(tmp_path):
    root = tmp_path / "notekit"
    one = replica.Replicas(root=root, hardware="HW-1")
    two = replica.Replicas(root=root, hardware="HW-2")
    with one.locked():
        a, _ = one.for_note(ACCOUNT, NOTE, None)
    with two.locked():
        b, _ = two.for_note(ACCOUNT, NOTE, None)
    assert a != b


def test_a_second_writer_waits_then_gives_up(replicas):
    other = replica.Replicas(root=replicas.root, hardware="HW-1")
    with replicas.locked():
        with pytest.raises(replica.ReplicaBusy):
            with other.locked(timeout=0.3):
                pass


# ---- the helper's interface -----------------------------------------------


def fake_helper(tmp_path: Path, payload: dict) -> Path:
    script = tmp_path / "notekit-native"
    script.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{json.dumps(payload)}'\n")
    script.chmod(0o755)
    return script


def test_a_missing_helper_is_a_refusal(monkeypatch, tmp_path):
    monkeypatch.setattr(wn, "HELPER", tmp_path / "absent")
    assert "not installed" in wn.preflight()[0]


def test_a_build_of_another_macos_version_is_a_refusal(monkeypatch, tmp_path):
    monkeypatch.setattr(wn, "HELPER", fake_helper(tmp_path, {"ok": True}))
    monkeypatch.setattr(wn, "macos_build", lambda: "99Z999")
    assert any("not on a version notekit supports" in p for p in wn.preflight())


@pytest.mark.parametrize("build", ["26A434", "26B131", "26C123", "26E5034a"])
def test_every_macos_27_build_runs(monkeypatch, tmp_path, build):
    """Validated or not, a macOS 27 build runs: the helper's manifest check and
    the check after the write are what guard a release not measured itself."""
    monkeypatch.setattr(wn, "HELPER", fake_helper(tmp_path, {"ok": True}))
    monkeypatch.setattr(wn, "macos_build", lambda: build)
    assert wn.preflight() == []


def test_a_macos_27_build_still_refuses_when_the_manifest_changed(monkeypatch, tmp_path):
    monkeypatch.setattr(wn, "HELPER", fake_helper(
        tmp_path, {"ok": False, "error": "ICNote noteWithIdentifier:context: changed"}))
    monkeypatch.setattr(wn, "macos_build", lambda: "26C123")
    assert any("preflight failed" in p and "changed" in p for p in wn.preflight())


@pytest.mark.parametrize("build, status", [
    ("26A434", "validated"),
    ("26B131", "validated"),
    ("26C123", "supported"),
    ("26E5034a", "supported"),
    ("25F71", "unsupported"),   # macOS 26
    ("27A5287g", "unsupported"),  # macOS 28
    ("2", "unsupported"),
    ("", "unsupported"),
])
def test_build_status(build, status):
    assert wn.build_status(build) == status


def test_a_helper_refusal_becomes_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(
        wn, "HELPER", fake_helper(tmp_path, {"ok": False, "error": "Notes.app is running"})
    )
    with pytest.raises(wn.NativeError, match="Notes.app is running"):
        wn.finish(NOTE, A, "0" * 64, [("#hub", "QZ")])


def requests_sent(monkeypatch) -> list[dict]:
    sent: list[dict] = []

    def fake_run(command, request=None, timeout=120):
        sent.append({"command": command, **(request or {})})
        return {"ok": True, "tags": [], "sizes": []}

    monkeypatch.setattr(wn, "run", fake_run)
    return sent


def test_a_finish_sends_no_switch_for_notes_being_open(monkeypatch):
    """Protocol 3 writes beside Notes.app whatever the request says."""
    sent = requests_sent(monkeypatch)
    wn.finish(NOTE, A, "0" * 64, [("#hub", "QZ")])
    assert "with_notes_open" not in sent[0]
    assert wn.PROTOCOL == 5


def test_the_native_writer_never_quits_notes(monkeypatch, replicas):
    """No quit, no nudge. Notes uploads on its own."""
    writer = wtags.NativeFinish(replicas)
    writer.wrote = True
    monkeypatch.setattr(wn, "quit_notes", tripwire("quitting Notes.app"))
    monkeypatch.setattr(wn, "launch_notes", tripwire("launching Notes.app"))
    monkeypatch.setattr(wn, "notes_running", lambda: True)
    monkeypatch.setattr(wn, "wait_for_upload", lambda pk, sized=(), timeout=0: False)
    out = writer.finish(7)
    assert any("upload pending" in line for line in out)


def test_with_notes_closed_it_is_started_hidden_and_quit_again(monkeypatch, replicas):
    calls = []
    writer = wtags.NativeFinish(replicas)
    writer.wrote, writer.was_running = True, False
    monkeypatch.setattr(wn, "notes_running", lambda: False)
    monkeypatch.setattr(wn, "launch_notes", lambda: calls.append("launch"))
    monkeypatch.setattr(wn, "quit_notes", lambda: calls.append("quit") or True)
    monkeypatch.setattr(wn, "wait_for_upload", lambda pk, sized=(), timeout=0: True)
    monkeypatch.setattr(writer, "revive_marked", lambda pk: [])
    out = writer.finish(7)
    assert calls == ["launch", "quit"]
    assert "uploaded: iCloud has the change" in out


def test_a_tag_marked_after_the_upload_is_revived(monkeypatch, replicas):
    writer = wtags.NativeFinish(replicas)
    writer.account, writer.note = ACCOUNT, NOTE
    revived = []

    class Measured:
        hashtags = ["#hub", "#prj"]

    class S:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def note_by_pk(self, pk):
            return None

    monkeypatch.setattr(wtags, "Store", lambda *a, **k: S())
    monkeypatch.setattr(wtags, "measure", lambda store, note: Measured())
    monkeypatch.setattr(wn, "marked_tags", lambda names: ["#prj"])
    monkeypatch.setattr(
        wn, "revive_tags",
        lambda note, rid, names: revived.append(names) or {"revived": names},
    )
    with replicas.locked():
        out = writer.revive_marked(7)
    assert revived == [["#prj"]]
    assert "revived" in out[0]


# ---- the native writer ----------------------------------------------------


def test_a_tag_that_was_last_takes_the_final_newline_with_it(monkeypatch, replicas):
    """A body write ends the note with a newline the note did not have."""
    seen = {}
    text = "Hub\nType: QZM1ZQ  and QZM2ZQ\n"

    class S:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def body_blob(self, pk):
            from tests.blob import body_blob

            return body_blob(text)

        def note_by_pk(self, pk):
            from notekit.db import Note

            return Note(pk=pk, title="Hub", folder_pk=2, trashed=False, created=None,
                        modified=None)

    def finish(note, rid, sha, targets, sizes=(), store_dir=None, links=()):
        seen.update(targets=targets, sizes=list(sizes))
        return wn.Finished(names=[n for n, _ in targets], sha256=sha, needs_push=True)

    monkeypatch.setattr(wtags, "Store", lambda *a, **k: S())
    monkeypatch.setattr(wn, "quit_notes", tripwire("quitting Notes.app"))
    monkeypatch.setattr(wn, "account_of", lambda store, pk: ACCOUNT)
    monkeypatch.setattr(wn, "finish", finish)
    writer = wtags.NativeFinish(replicas)
    with replicas.locked():
        base = writer.put(NOTE, 7, [("QZM1ZQ", "#hub"), ("QZM2ZQ", "#prj")], True)
    assert base == text
    assert seen["targets"] == [("#hub", "QZM1ZQ"), ("#prj", "QZM2ZQ\n")]
    assert seen["sizes"] == []


# ---- who runs the helper ------------------------------------------------

CONVERTED = {"length": 1, "attachments": 0, "attachments_with_bytes": 0,
             "links": 0, "table_cells": 0}


def test_a_tagged_edit_goes_native_by_default(harness, monkeypatch, capsys):  # noqa: F811
    ws, _, _ = harness
    monkeypatch.setattr(wn, "preflight", lambda: [])
    monkeypatch.setattr(wtags, "type_tags", tripwire("typing"))
    monkeypatch.setattr(wtags.wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    for path in ([], ["--path", "paste"]):
        code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), *path)
        assert code == 0
        assert "then the tags are written natively" in out
        # Applied, it proves the helper can run, then snapshots before writing.
        with pytest.raises(Tripwire, match="snapshot.take"):
            cli.main(["edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *path])
        capsys.readouterr()


def test_an_untagged_edit_never_runs_the_native_helper(harness, monkeypatch, tmp_path):  # noqa: F811
    from dataclasses import replace

    from tests.blob import body_blob
    from tests.test_tag_refusals import working_set

    store = cli.Store
    store.note = replace(store.note, attachments=[])
    store.blob = body_blob("Hub\nType: plain")
    ws = working_set(tmp_path / "plain", "<div><h1>Hub</h1></div><div>Type: plain</div>", [])
    monkeypatch.setattr(wn, "run", tripwire("the native helper"))
    monkeypatch.setattr(wn, "preflight", tripwire("the native preflight"))
    monkeypatch.setattr(wtags.wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    for path in ([], ["--path", "paste"]):
        with pytest.raises(Tripwire, match="snapshot.take"):
            cli.main(["edit", "--path", "headless", "p7", "--from", str(ws), "--apply", *path])


def test_asking_for_typing_never_runs_the_native_helper(harness, monkeypatch, capsys):  # noqa: F811
    ws, _, _ = harness
    monkeypatch.setattr(wn, "run", tripwire("the native helper"))
    monkeypatch.setattr(wn, "preflight", tripwire("the native preflight"))
    monkeypatch.setattr(wtags.wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    for path in ([], ["--path", "paste"]):
        code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--tags", "typed", *path)
        assert code == 0  # the dry run, typing switched on by the harness
        assert "then the tags are typed back" in out


def test_native_that_cannot_run_refuses_and_never_types(harness, monkeypatch, capsys):  # noqa: F811
    ws, _, _ = harness
    monkeypatch.setattr(wn, "HELPER", Path("/nonexistent/notekit-native"))
    monkeypatch.setattr(wtags, "type_tags", tripwire("typing"))
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--apply")
    assert code == 2
    assert "native write cannot run here" in out
    assert "Nothing was written" in out


def test_native_does_not_need_the_typing_switch(harness, monkeypatch, capsys):  # noqa: F811
    """The default works with typing switched off, as it ships."""
    ws, _, _ = harness
    monkeypatch.delenv(tags.SWITCH)
    monkeypatch.setattr(wn, "preflight", lambda: [])
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws))
    assert code == 0
    assert "written natively" in out
    assert "dry run" in out


# ---- --finish, and --tags as its alias ---------------------------------


def test_finish_ui_is_the_same_as_tags_typed(harness, monkeypatch, capsys):  # noqa: F811
    ws, _, _ = harness
    monkeypatch.setattr(wn, "preflight", tripwire("the native preflight"))
    for spelling in (["--finish", "ui"], ["--tags", "typed"]):
        code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), *spelling)
        assert code == 0
        assert "then the tags are typed back" in out


def test_finish_and_tags_that_disagree_refuse(harness, capsys):  # noqa: F811
    ws, _, _ = harness
    code = cli.main(["edit", "--path", "headless", "p7", "--from", str(ws), "--finish", "native",
                     "--tags", "typed"])
    out = capsys.readouterr()
    assert code != 0
    assert "disagree" in out.out + out.err


def test_finish_native_and_tags_native_agree(harness, monkeypatch, capsys):  # noqa: F811
    ws, _, _ = harness
    monkeypatch.setattr(wn, "preflight", lambda: [])
    code, out = run(capsys, "edit", "--path", "headless", "p7", "--from", str(ws), "--finish", "native",
                    "--tags", "native")
    assert code == 0
    assert "written natively" in out


def test_a_lone_tag_marked_by_a_move_is_revived(monkeypatch):
    """A move makes Notes mark a tag no other note holds."""
    from notekit import replica, write_native
    from notekit import write_tags as wtags

    state = {"marked": ["#solo"]}
    revived = []

    class Measured:
        hashtags = ["#solo"]

    class FakeStore:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def note_by_pk(self, pk):
            return object()

    def revive(note, rid, names, store_dir=None):
        revived.append((note, names))
        state["marked"] = []
        return {"revived": names}

    monkeypatch.setattr(wtags, "Store", FakeStore)
    monkeypatch.setattr(wtags, "measure", lambda store, note: Measured)
    monkeypatch.setattr(write_native, "account_of", lambda store, pk: "ACCOUNT")
    monkeypatch.setattr(write_native, "marked_tags", lambda names: list(state["marked"]))
    monkeypatch.setattr(write_native, "preflight", lambda: [])
    monkeypatch.setattr(write_native, "revive_tags", revive)
    monkeypatch.setattr(replica.Replicas, "locked", _no_lock, raising=False)
    monkeypatch.setattr(replica.Replicas, "for_note", lambda self, a, n, b: ("RID", None))

    lines = wtags.revive_after_move(7, "NOTE", wait=0)
    assert revived == [("NOTE", ["#solo"])]
    assert lines == ["Notes marked #solo for deletion at the move; revived"]

    state["marked"] = ["#solo"]
    monkeypatch.setattr(write_native, "preflight", lambda: ["the helper is missing"])
    lines = wtags.revive_after_move(7, "NOTE", wait=0)
    assert len(lines) == 1 and lines[0].startswith("WARNING")
    assert "Undo" in lines[0]

    state["marked"] = []
    assert wtags.revive_after_move(7, "NOTE", wait=0) == []


def _no_lock(self):
    import contextlib

    return contextlib.nullcontext()
