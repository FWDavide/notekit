"""Checklists through edit --path native, live, in the sandbox, with Notes.app open.

Writes to the real store, beside the running Notes.app. It creates one note in
the sandbox folder, writes to nothing else, and trashes it at the end.

  C1  three new checklist items, one ticked, added to a plain note
  C2  an item ticked, one unticked, one edited with a link, one added, and a
      plain line deleted, in one save
  C3  an item deleted and a ticked item added at the very end, where Notes
      adds a new line of its own
  C4  a body line turned into a ticked item and an item into a body line,
      through Notes' own setTextStyle
  R1  turning the title line into an item is refused and nothing changes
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

from notekit import chips, ids, native_text, native_ws, ops, protobuf  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-checklist-{RUN}")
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


def read_native(pk: int, name: str) -> Path:
    ws = SCRATCH / name
    code, out = cli("read", f"p{pk}", "--format", "native", "--out", str(ws), "--force")
    if code != 0:
        raise RuntimeError(out)
    return ws


def edited(pk: int, step: str, change, links_wanted=()) -> None:
    ws = read_native(pk, step.lower())
    source = (ws / "note.txt").read_text(encoding="utf-8")
    new_source = change(source.split("\n"))
    (ws / "note.txt").write_text(new_source, encoding="utf-8")
    parsed = native_ws.parse(new_source)
    want_text, want_checks = parsed.text, parsed.checks
    if want_checks and want_checks[-1] is not None:
        want_text, want_checks = want_text + "\n", want_checks + [None]
    blob0, o0, _ = state(pk)
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "native", "--apply")
    blob1, o1, _ = state(pk)
    text1 = protobuf.note_text(blob1)
    styles = protobuf.paragraph_styles(blob1)
    check(f"{step} exits cleanly", code == 0, f"exit {code}")
    check(f"{step} reported verified", "edited natively and verified" in out)
    check(f"{step} the text exactly as note.txt says", text1 == want_text)
    check(f"{step} every line ticked or not as note.txt says",
          native_ws.line_checks(text1, styles) == want_checks)
    items = [s for s in dict.fromkeys(styles) if protobuf.checklist_state(s) is not None]
    identities = [protobuf.without_done(s) for s in items]
    check(f"{step} every item has its own todo", len(set(identities)) == len(identities),
          f"{len(items)} item style(s)")
    check(f"{step} every paragraph has one style", not native_text.mixed_paragraphs(text1, styles))
    urls = {lk.url for lk in protobuf.links(blob1)}
    check(f"{step} links as edited", all(u in urls for u in links_wanted))
    check(f"{step} nothing lost", o0.regressions(o1) == [], str(o0.regressions(o1)))
    check(f"{step} replica invariant holds", not protobuf.replica_violations(blob1))
    check(f"{step} Notes.app still running", wn.notes_running())


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}", flush=True)
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()
    a = create_plain(f"live_check_A {RUN}", ["a plain line", "the end"])

    def c1(lines):
        at = lines.index("a plain line") + 1
        lines[at:at] = ["- [ ] first item", "- [ ] second item", "- [x] third item"]
        return "\n".join(lines)

    edited(a, "C1", c1)

    def c2(lines):
        lines = [ln for ln in lines if ln != "a plain line"]
        lines = ["- [x] first item" if ln == "- [ ] first item" else
                 "- [ ] third item" if ln == "- [x] third item" else
                 "- [ ] second item, edited [here](https://example.com/c2)"
                 if ln == "- [ ] second item" else ln for ln in lines]
        at = lines.index("- [ ] third item") + 1
        lines.insert(at, "- [ ] fourth item")
        return "\n".join(lines)

    edited(a, "C2", c2, links_wanted=["https://example.com/c2"])

    def c3(lines):
        lines = [ln for ln in lines if not ln.startswith("- [ ] second item")]
        while lines and lines[-1] == "":
            lines.pop()
        lines.append("- [x] the last item")
        return "\n".join(lines)

    edited(a, "C3", c3)

    def c4(lines):
        return "\n".join("- [x] the end" if ln == "the end" else
                         "first item" if ln == "- [x] first item" else ln for ln in lines)

    edited(a, "C4", c4)

    r1 = read_native(a, "r1")
    source = (r1 / "note.txt").read_text(encoding="utf-8")
    (r1 / "note.txt").write_text("- [ ] " + source, encoding="utf-8")
    blob0 = state(a)[0]
    code, out = cli("edit", f"p{a}", "--from", str(r1), "--path", "native", "--apply")
    check("R1 turning the title into an item refused", code != 0 and "is the title" in out,
          f"exit {code}")
    check("R1 the note unchanged", state(a)[0] == blob0)

    check("U Notes.app was never quit", wn.notes_running())
    started = time.time()
    while time.time() - started < 120 and wn.needs_push(a):
        time.sleep(3)
    print(f"  [INFO] U uploaded: {wn.needs_push(a) is False} after "
          f"{time.time() - started:.0f}s of waiting (reported, not counted)", flush=True)
    after = fingerprint()
    changed = sorted(pk for pk in fence if after.get(pk) != fence[pk])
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
