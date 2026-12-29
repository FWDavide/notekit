"""Does `notekit move` mark a tag only the moved note holds? Live, in the sandbox.

A control run, and the check for its fix. Writes to the real store,
with Notes.app open. It makes a folder inside the sandbox folder if there is not
one yet, `⚙︎ Notekit Moved`, and one note in the sandbox holding a tag no other
note holds, written natively. Then:

  M1  `notekit move` into the inner folder: Notes marks the tag (control run
      WRJP), and notekit takes the mark off; the tag live 30 seconds on
  M2  `notekit move` back: the same
  U   the note uploads, the tag live and still live a minute later, and no
      note outside the run changed

The note is trashed at the end, which marks its lone tag as Notes always does
for a deleted note. Nothing outside the sandbox folder is touched.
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

from notekit import ids, ops, osa  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
INNER = "⚙︎ Notekit Moved"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
TAG = f"#nkmove{RUN.lower()}"
SCRATCH = Path(f"/tmp/notekit-live-move-{RUN}")

results: list[tuple[str, bool, str]] = []
transcript: list[str] = []
made: list[int] = []

ENSURE_INNER = """
on run argv
    tell application "Notes"
        tell account 1
            set outer to folder (item 1 of argv)
            if not (exists folder (item 2 of argv) of outer) then
                make new folder at outer with properties {name:(item 2 of argv)}
            end if
            return id of folder (item 2 of argv) of outer
        end tell
    end tell
end run
"""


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


def fingerprint() -> dict[int, str]:
    out = {}
    with Store() as store:
        for n in store.live_notes():
            # Earlier runs' notes, which Notes may still be saving into
            # Recently Deleted, are not notes outside the run.
            if n.pk in made or (n.title or "").startswith("live_"):
                continue
            blob = store.body_blob(n.pk) or b""
            out[n.pk] = f"{n.modified} {hashlib.sha256(blob).hexdigest()[:16]}"
    return out


def wait_for(title: str, timeout: float = 40) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with Store() as store:
            for n in store.live_notes():
                if n.title == title and store.body_blob(n.pk):
                    return n.pk
        time.sleep(1)
    raise RuntimeError(f"{title!r} never reached the database")


def watch_mark(seconds: float) -> tuple[bool, bool]:
    """(marked at any point, marked at the end) over the next `seconds`."""
    ever = False
    deadline = time.time() + seconds
    while time.time() < deadline:
        ever = ever or bool(wn.marked_tags([TAG]))
        time.sleep(1)
    return ever, bool(wn.marked_tags([TAG]))


def tags_of(pk: int) -> list[str]:
    with Store() as store:
        return measure(store, store.note_by_pk(pk)).hashtags


def move(pk: int, to: str, step: str) -> None:
    code, out = cli("move", f"p{pk}", "--to", to, "--apply")
    check(f"{step} move exits cleanly", code == 0, f"exit {code}: {out.strip()[-160:]}")
    ever, end = watch_mark(30)
    revived = "revived" in out
    check(f"{step} the tag still in the note", tags_of(pk) == [TAG], str(tags_of(pk)))
    print(f"    {step}: marked by Notes {'yes' if ever or revived else 'no'}, "
          f"notekit revived it: {'yes' if revived else 'no'}, marked after 30 s: "
          f"{'yes' if end else 'no'}", flush=True)
    transcript.append(f"{step}: marked {ever or revived}, revived {revived}, end {end}")
    check(f"{step} notekit revived the mark Notes made", revived)
    check(f"{step} the tag live 30 s after the move", not end)


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    osa.run(ENSURE_INNER, [SANDBOX, INNER])
    print(f"run {RUN}, tag {TAG}", flush=True)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()

    title = f"live_move {RUN}"
    src = SCRATCH / "m.html"
    src.write_text(f"<div>{title}</div><div>Type: WHERE-TAG</div>", encoding="utf-8")
    ops.create(SANDBOX, str(src))
    pk = wait_for(title)
    made.append(pk)
    ws = SCRATCH / "ws"
    cli("read", "--format", "html", f"p{pk}", "--out", str(ws), "--force")
    body = (ws / "body.html").read_text(encoding="utf-8")
    (ws / "body.html").write_text(
        body.replace("WHERE-TAG", f'<img data-notekit-tag="{TAG}">'), encoding="utf-8")
    code, out = cli("edit", "--path", "headless", f"p{pk}", "--from", str(ws), "--apply")
    check("setup: the tag written natively", code == 0 and tags_of(pk) == [TAG],
          f"exit {code}, tags {tags_of(pk)}")
    deadline = time.time() + 300
    while time.time() < deadline and wn.needs_push(pk):
        time.sleep(3)
    check("setup: the note uploaded, the tag live",
          wn.needs_push(pk) is False and not wn.marked_tags([TAG]))

    move(pk, INNER, "M1")
    move(pk, SANDBOX, "M2")

    deadline = time.time() + 300
    while time.time() < deadline and wn.needs_push(pk):
        time.sleep(3)
    check("U the note uploaded", wn.needs_push(pk) is False)
    check("U the tag live", not wn.marked_tags([TAG]))
    time.sleep(60)
    check("U the tag still live a minute later", not wn.marked_tags([TAG]))
    after = fingerprint()
    changed = sorted(p for p in fence if after.get(p) != fence[p])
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
