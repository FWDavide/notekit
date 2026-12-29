"""Note-link chips put back natively, live, in the sandbox, with Notes.app open.

Writes to the real store, beside the running Notes.app, which uploads the
changes on its own. It creates three notes in the sandbox folder, writes to
nothing else, and trashes all three at the end. The paste steps bring Notes to
the front for a few seconds, as the paste path always does. Every edit leaves
out `--finish`, so it runs the default route.

  L1  a chip added natively to a plain note through its working set, pointing
      at the run's target note, on the headless path
  L2  a no-op edit keeps the text and the chip exactly: read carries it as a
      placeholder, edit puts a new chip back over its marker
  P1  a chip added to a note with an image, through the paste path, image kept
  P2  a forced regression (the image deleted) rolls back through paste and
      native, with the text, the chip and the image back
  L3  deleting the placeholder removes the chip, not reported as loss
  U   Notes.app was never quit, every note uploads on its own within five
      minutes, as verified, and no note outside the run changed
"""

from __future__ import annotations

import base64
import hashlib
import random
import string
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notekit import chips, decompose, ids, ops, protobuf  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-links-{RUN}")
OBJ = protobuf.OBJECT_REPLACEMENT

results: list[tuple[str, bool, str]] = []
transcript: list[str] = []
made: list[int] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    line = f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else "")
    print(line, flush=True)
    transcript.append(line)


def show(s: str) -> str:
    return s.replace(OBJ, "[OBJ]").replace("\n", " | ")


def cli(*args: str) -> tuple[int, str]:
    proc = subprocess.run([NOTEKIT, *args], capture_output=True, text=True)
    out = proc.stdout + proc.stderr
    transcript.append(f"\n$ notekit {' '.join(args)}\n{out.rstrip()}")
    return proc.returncode, out


def state(pk: int):
    """Text, measurement, the chips' targets in the text, replica problems."""
    with Store() as store:
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk)
        linked = [c.target for c in chips.located(store, note) if c.anchored]
        return (protobuf.note_text(blob) if blob else "", measure(store, note), linked,
                protobuf.replica_violations(blob) if blob else [])


def wait_for(title: str, timeout: float = 40) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with Store() as store:
            for n in store.live_notes():
                if n.title == title and store.body_blob(n.pk):
                    return n.pk
        time.sleep(1)
    raise RuntimeError(f"{title!r} never reached the database")


def read(pk: int, label: str) -> Path:
    out = SCRATCH / label
    code, text = cli("read", "--format", "html", f"p{pk}", "--out", str(out), "--force")
    if code != 0:
        raise RuntimeError(f"read failed: {text}")
    return out


def edit_body(ws: Path, old: str, new: str) -> None:
    body = (ws / "body.html").read_text(encoding="utf-8")
    if old not in body:
        raise RuntimeError(f"{old!r} is not in {ws}/body.html")
    (ws / "body.html").write_text(body.replace(old, new, 1), encoding="utf-8")


def link(uuid: str) -> str:
    return f'<img data-notekit-link="{uuid}">'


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


def create_plain(title: str, lines: list[str]) -> int:
    src = SCRATCH / f"{title.split()[0]}.html"
    src.write_text("".join(f"<div>{line}</div>" for line in [title, *lines]), encoding="utf-8")
    ops.create(SANDBOX, str(src))
    pk = wait_for(title)
    made.append(pk)
    return pk


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}", flush=True)
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()

    t = create_plain(f"live_native_T {RUN}", ["the note the chips open"])
    with Store() as store:
        target = store.note_identifier(t).upper()
    lpk = create_plain(f"live_native_L {RUN}", ["see WHERE-LINK here", "end"])

    # L1: a chip added on the headless path
    ws = read(lpk, "l1")
    edit_body(ws, "WHERE-LINK", link(target))
    code, out = cli("edit", "--path", "headless", f"p{lpk}", "--from", str(ws), "--apply")
    t1, o1, c1, bad1 = state(lpk)
    check("L1 exits cleanly", code == 0, f"exit {code}")
    check("L1 the chip opens the target", c1 == [target], str(c1))
    check("L1 text exactly as asked", f"see {OBJ} here\nend" in t1, repr(show(t1)))
    check("L1 replica invariant holds", not bad1, str(bad1))
    check("L1 Notes.app still running", wn.notes_running())

    # L2: a no-op keeps it
    ws = read(lpk, "l2")
    placed = chips.placeholders_in((ws / "body.html").read_text(encoding="utf-8"))
    check("L2 read carries the chip as a placeholder", placed == [target], str(placed))
    code, out = cli("edit", "--path", "headless", f"p{lpk}", "--from", str(ws), "--apply")
    t2, o2, c2, bad2 = state(lpk)
    check("L2 no-op exits cleanly", code == 0, f"exit {code}")
    check("L2 identical text", t2 == t1, "" if t2 == t1 else f"{show(t1)!r} -> {show(t2)!r}")
    check("L2 the chip kept", c2 == [target], str(c2))
    check("L2 replica invariant holds", not bad2, str(bad2))

    # P: a note with an image, through the paste path
    png = write_png(SCRATCH / "p.png")
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title_p = f"live_native_P {RUN}"
    html = (f"<div>{title_p}</div><div>A line of body text.</div>"
            f'<div><img src="data:image/png;base64,{data}"></div>'
            "<div>after the image WHERE-P</div>")
    decompose.write_working_set(SCRATCH / "build-p", html, {}, [])
    code, out = cli("create", "--folder", SANDBOX, "--from", str(SCRATCH / "build-p"),
                    "--path", "paste", "--apply")
    if code != 0 or "NOT yet verified" in out:
        check("P created through the paste path", False, out.strip().splitlines()[-1])
        return finish()
    p = wait_for(title_p)
    made.append(p)
    ws = read(p, "p1")
    edit_body(ws, "WHERE-P", link(target))
    code, out = cli("edit", f"p{p}", "--from", str(ws), "--path", "paste", "--apply")
    tp1, op1, cp1, badp1 = state(p)
    check("P1 exits cleanly", code == 0, f"exit {code}")
    check("P1 chip in, image kept", cp1 == [target] and op1.referenced_images == 1,
          f"chips {cp1}, images {op1.referenced_images}")
    check("P1 replica invariant holds", not badp1, str(badp1))

    ws = read(p, "p2")
    edit_body(ws, '<img data-notekit="0">', "")
    code, out = cli("edit", f"p{p}", "--from", str(ws), "--path", "paste", "--apply")
    tp2, op2, cp2, badp2 = state(p)
    check("P2 regression detected and rolled back",
          code == 3 and "REGRESSION DETECTED" in out, f"exit {code}")
    check("P2 rollback verified", "rolled back from" in out and "INCOMPLETE" not in out)
    check("P2 identical text", tp2 == tp1, "" if tp2 == tp1 else f"{show(tp1)!r} -> {show(tp2)!r}")
    check("P2 chip and image back", cp2 == [target] and op2.referenced_images == 1,
          f"chips {cp2}, images {op2.referenced_images}")
    check("P2 replica invariant holds", not badp2, str(badp2))

    # L3: removed on purpose
    ws = read(lpk, "l3")
    body = (ws / "body.html").read_text(encoding="utf-8")
    (ws / "body.html").write_text(chips.PLACEHOLDER.sub("", body), encoding="utf-8")
    code, out = cli("edit", "--path", "headless", f"p{lpk}", "--from", str(ws), "--apply")
    t3, o3, c3, _ = state(lpk)
    check("L3 removal exits cleanly", code == 0, f"exit {code}")
    check("L3 removal not reported as loss", "lost" not in out)
    check("L3 no chip left", c3 == [], str(c3))
    check("L3 text lost only the chip", t3 == t2.replace(f"see {OBJ} here", "see  here"),
          repr(show(t3)))

    # U: left alone, Notes uploads everything
    check("U Notes.app was never quit", wn.notes_running())
    deadline = time.time() + 300
    while time.time() < deadline and any(wn.needs_push(pk) for pk in (lpk, p)):
        time.sleep(3)
    check("U the plain note uploaded on its own", wn.needs_push(lpk) is False)
    check("U the image note uploaded on its own", wn.needs_push(p) is False)
    tu, _, cu, _ = state(p)
    check("U the image note is as verified", tu == tp2 and cu == [target], str(cu))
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
