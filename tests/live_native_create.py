"""create --path native, live, in the sandbox, with Notes.app open.

Writes to the real store, beside the running Notes.app. It creates notes only
in the sandbox folder, writes to nothing else, and trashes them at the end.

  N1  a note made natively from note.txt: a title, a link, two checklist
      items, one ticked. The text, title, folder, styles and items exactly as
      planned, and its document holds notekit's replica alone
  N2  the new note edited natively straight after: an item ticked, a line added
  R1  note.txt with an attachment token is refused and no note is made
  U   Notes.app was never quit, no note outside the run changed; whether the
      note has uploaded is reported, not counted
"""

from __future__ import annotations

import hashlib
import random
import string
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notekit import chips, ids, native_ws, ops, protobuf  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-create-{RUN}")
OBJ = protobuf.OBJECT_REPLACEMENT

results: list[tuple[str, bool, str]] = []
transcript: list[str] = []
made: list[int] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    line = f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else "")
    print(line, flush=True)
    transcript.append(line)


def cli(*args: str) -> tuple[int, str]:
    proc = subprocess.run([NOTEKIT, *args], capture_output=True, text=True)
    out = proc.stdout + proc.stderr
    transcript.append(f"\n$ notekit {' '.join(args)}\n{out.rstrip()}")
    return proc.returncode, out


def state(pk: int):
    with Store() as store:
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk) or b""
        linked = [c.target for c in chips.located(store, note) if c.anchored]
        return blob, measure(store, note), linked


def wait_for(title: str, timeout: float = 40) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with Store() as store:
            for n in store.live_notes():
                if n.title == title and store.body_blob(n.pk):
                    return n.pk
        time.sleep(1)
    raise RuntimeError(f"{title!r} never reached the database")


def fingerprint() -> dict[int, str]:
    out = {}
    with Store() as store:
        for n in store.live_notes():
            if n.pk in made or (n.title or "").startswith("live_"):
                continue
            blob = store.body_blob(n.pk) or b""
            out[n.pk] = f"{n.modified} {hashlib.sha256(blob).hexdigest()[:16]}"
    return out


def create_plain(title: str, lines: list[str]) -> int:
    src = SCRATCH / f"{title.split()[0]}.html"
    src.write_text("".join(f"<div>{line}</div>" for line in [title, *lines]), encoding="utf-8")
    ops.create(SANDBOX, str(src))
    pk = wait_for(title)
    made.append(pk)
    return pk


def sandbox_titles() -> list[str]:
    with Store() as store:
        folders = store.folders()
        pk = next(f.pk for f in folders.values() if f.name == SANDBOX)
        return sorted(n.title or "" for n in store.live_notes() if n.folder_pk == pk)


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}", flush=True)
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()

    title = f"live_create_N {RUN}"
    src = SCRATCH / "note.txt"
    src.write_text(f"{title}\na line with [a link](https://example.com/n1)\n"
                   "- [ ] first item\n- [x] second item", encoding="utf-8")
    code, out = cli("create", "--folder", SANDBOX, "--from", str(src), "--path", "native",
                    "--apply")
    check("N1 exits cleanly", code == 0, f"exit {code}")
    check("N1 reported verified", "created natively and verified" in out)
    pk = None
    with Store() as store:
        pk = next((n.pk for n in store.live_notes() if n.title == title), None)
    check("N1 the note is in the sandbox with its title", pk is not None)
    if pk is None:
        return finish()
    made.append(pk)
    blob, _, _ = state(pk)
    text = protobuf.note_text(blob)
    styles = protobuf.paragraph_styles(blob)
    want = f"{title}\na line with a link\nfirst item\nsecond item\n"
    check("N1 the text exactly as note.txt says", text == want)
    check("N1 the first line in the title style", styles[0].startswith(b"\x08\x00"))
    check("N1 no font of its own, so Notes' own text sizes", protobuf.font_runs(blob) == [])
    check("N1 the items as planned",
          native_ws.line_checks(text, styles) == [None, None, False, True, None])
    check("N1 the link there", [lk.url for lk in protobuf.links(blob)] == ["https://example.com/n1"])
    table = [r for r, _ in protobuf.replica_table(blob)]
    check("N1 the document holds one replica, notekit's", len(table) == 1, str(len(table)))
    check("N1 replica invariant holds", not protobuf.replica_violations(blob))
    check("N1 Notes.app still running", wn.notes_running())

    ws_dir = SCRATCH / "n2"
    cli("read", f"p{pk}", "--format", "native", "--out", str(ws_dir), "--force")
    source = (ws_dir / "note.txt").read_text(encoding="utf-8")
    (ws_dir / "note.txt").write_text(
        source.replace("- [ ] first item", "- [x] first item\nan added line"), encoding="utf-8")
    code, out = cli("edit", f"p{pk}", "--from", str(ws_dir), "--path", "native", "--apply")
    blob, _, _ = state(pk)
    text = protobuf.note_text(blob)
    check("N2 exits cleanly", code == 0, f"exit {code}")
    check("N2 reported verified", "edited natively and verified" in out)
    check("N2 the item ticked and the line added",
          native_ws.line_checks(text, protobuf.paragraph_styles(blob))
          == [None, None, True, None, True, None])

    before = sandbox_titles()
    bad = SCRATCH / "bad.txt"
    bad.write_text(f"live_create_bad {RUN}\n\u27e6image 1\u27e7", encoding="utf-8")
    code, out = cli("create", "--folder", SANDBOX, "--from", str(bad), "--path", "native",
                    "--apply")
    check("R1 a token refused", code == 2 and "attachment token" in out, f"exit {code}")
    check("R1 no note made", sandbox_titles() == before)

    check("U Notes.app was never quit", wn.notes_running())
    started = time.time()
    while time.time() - started < 120 and wn.needs_push(pk):
        time.sleep(3)
    print(f"  [INFO] U uploaded: {wn.needs_push(pk) is False} after "
          f"{time.time() - started:.0f}s of waiting (reported, not counted)", flush=True)
    after = fingerprint()
    changed = sorted(k for k in fence if after.get(k) != fence[k])
    check("U no note outside the run changed", not changed, f"changed: {changed}")
    return finish()


def finish() -> int:
    with Store() as store:
        uuid = ids.store_uuid(store)
    for pk in made:
        try:
            ops.trash(ids.applescript_id(uuid, pk))
        except Exception:  # noqa: BLE001
            print(f"  could not trash p{pk}")
    print(f"\n  trashed {len(made)} probe note(s)")
    (SCRATCH / "transcript.txt").write_text("\n".join(transcript), encoding="utf-8")
    print(f"  transcript at {SCRATCH / 'transcript.txt'}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        finish()
        raise
