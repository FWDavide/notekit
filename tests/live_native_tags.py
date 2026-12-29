"""Native tags, live, in the sandbox, with Notes.app left open.

Writes through NotesShared to the live store while Notes.app runs, and Notes
uploads the change on its own. It creates two notes in the sandbox folder,
writes to nothing else, and trashes both at the end. No keystroke is typed by
the native route; the paste steps drive the UI as the paste path always does.
Every edit leaves out `--tags`, so it runs the default route.

  B1  tags added to a plain note natively: one mid-line, one the very last thing
  B2  a no-op edit keeps the text and the tags exactly
  B3  deleting a tag placeholder removes that tag, not reported as loss
  A1  tags added natively to a note with an image, through the paste path,
      which leaves that note in front in Notes
  A2  a forced regression (the image deleted) rolls back through paste and
      native with the text and tags intact
  U   Notes.app was never quit, both notes upload on their own within five
      minutes with the text as verified and every tag live, and no note
      outside the run changed
"""

from __future__ import annotations

import base64
import random
import string
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hashlib  # noqa: E402

from notekit import decompose, ids, ops, protobuf  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-native-{RUN}")
OBJ = protobuf.OBJECT_REPLACEMENT

results: list[tuple[str, bool, str]] = []
transcript: list[str] = []
made: list[int] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    line = f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else "")
    print(line)
    transcript.append(line)


def show(s: str) -> str:
    return s.replace(OBJ, "[OBJ]").replace("\n", " | ")


def cli(*args: str) -> tuple[int, str]:
    proc = subprocess.run([NOTEKIT, *args], capture_output=True, text=True)
    out = proc.stdout + proc.stderr
    transcript.append(f"\n$ notekit {' '.join(args)}\n{out.rstrip()}")
    return proc.returncode, out


def state(pk: int):
    with Store() as store:
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk)
        return (protobuf.note_text(blob) if blob else "", measure(store, note),
                protobuf.replica_violations(blob) if blob else [])


def wait_for(title: str, timeout: float = 30) -> int:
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


def tag(name: str) -> str:
    return f'<img data-notekit-tag="{name}">'


def fingerprint() -> dict[int, str]:
    """Every live note outside the run: its modification date and body hash."""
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


def uploaded_and_live(pks: list[int], timeout: float = 300) -> dict[int, bool]:
    """Wait until every note uploaded, or the timeout. {pk: uploaded}."""
    deadline = time.time() + timeout
    done: dict[int, bool] = {pk: False for pk in pks}
    while time.time() < deadline and not all(done.values()):
        for pk in pks:
            done[pk] = done[pk] or wn.needs_push(pk) is False
        time.sleep(3)
    return done


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}")
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()
    # ---- B: a plain note --------------------------------------------
    title_b = f"live_native_B {RUN}"
    src = SCRATCH / "b.html"
    src.write_text(
        f"<div>{title_b}</div><div>plain WHERE-MID line</div><div>end WHERE-END</div>",
        encoding="utf-8",
    )
    ops.create(SANDBOX, str(src))
    b = wait_for(title_b)
    made.append(b)

    ws = read(b, "b1")
    edit_body(ws, "WHERE-MID", tag("#nknmid"))
    edit_body(ws, "WHERE-END", tag("#nknend"))
    code, out = cli("edit", "--path", "headless", f"p{b}", "--from", str(ws), "--apply")
    t1, o1, bad1 = state(b)
    check("B1 native add exits cleanly", code == 0, f"exit {code}")
    check("B1 both tags are in the note", sorted(o1.hashtags) == ["#nknend", "#nknmid"],
          str(o1.hashtags))
    check("B1 text is exactly as asked",
          t1.startswith(title_b) and f"plain {OBJ} line\nend {OBJ}" in t1, repr(show(t1)))
    check("B1 replica invariant holds", not bad1, str(bad1))
    check("B1 upload reported", "uploaded: iCloud" in out or "upload pending" in out)
    check("B1 Notes.app still running", wn.notes_running())

    ws = read(b, "b2")
    code, out = cli("edit", "--path", "headless", f"p{b}", "--from", str(ws), "--apply")
    t2, o2, bad2 = state(b)
    check("B2 no-op exits cleanly", code == 0, f"exit {code}")
    check("B2 no-op: identical text", t2 == t1, "" if t2 == t1 else f"{show(t1)!r} -> {show(t2)!r}")
    check("B2 no-op: identical tags", sorted(o2.hashtags) == sorted(o1.hashtags), str(o2.hashtags))
    check("B2 replica invariant holds", not bad2, str(bad2))

    ws = read(b, "b3")
    edit_body(ws, tag("#nknmid"), "")
    code, out = cli("edit", "--path", "headless", f"p{b}", "--from", str(ws), "--apply")
    t3, o3, _ = state(b)
    check("B3 removal exits cleanly", code == 0, f"exit {code}")
    check("B3 removal not reported as loss", "tags lost" not in out)
    check("B3 only #nknend left", o3.hashtags == ["#nknend"], str(o3.hashtags))
    check("B3 text lost only the tag", t3 == t2.replace(f"plain {OBJ} line", "plain  line"),
          repr(show(t3)))

    # ---- A: a note with an image -------------------------------------
    png = write_png(SCRATCH / "a.png")
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title_a = f"live_native_A {RUN}"
    html = (
        f"<div>{title_a}</div><div>A line of body text.</div>"
        f'<div><img src="data:image/png;base64,{data}"></div>'
        "<div>after the image WHERE-A</div>"
    )
    decompose.write_working_set(SCRATCH / "build-a", html, {}, [])
    code, out = cli("create", "--folder", SANDBOX, "--from", str(SCRATCH / "build-a"),
                    "--path", "paste", "--apply")
    if code != 0:
        check("A created through the paste path", False, out.strip().splitlines()[-1])
        return finish()
    a = wait_for(title_a)
    made.append(a)
    ws = read(a, "a1")
    edit_body(ws, "WHERE-A", tag("#nknimg"))
    code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "paste",
                    "--apply")
    ta1, oa1, bada1 = state(a)
    check("A1 native add on the paste path exits cleanly", code == 0, f"exit {code}")
    check("A1 tag in, image kept", oa1.hashtags == ["#nknimg"] and oa1.referenced_images == 1,
          f"tags {oa1.hashtags}, images {oa1.referenced_images}")
    check("A1 replica invariant holds", not bada1, str(bada1))

    ws = read(a, "a2")
    edit_body(ws, '<img data-notekit="0">', "")
    code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "paste",
                    "--apply")
    ta2, oa2, bada2 = state(a)
    check("A2 forced regression detected and rolled back",
          code == 3 and "REGRESSION DETECTED" in out, f"exit {code}")
    check("A2 rollback verified", "text and tags verified" in out)
    check("A2 after rollback: identical text", ta2 == ta1,
          "" if ta2 == ta1 else f"{show(ta1)!r} -> {show(ta2)!r}")
    check("A2 after rollback: tag and image back",
          oa2.hashtags == ["#nknimg"] and oa2.referenced_images == 1,
          f"tags {oa2.hashtags}, images {oa2.referenced_images}")
    check("A2 replica invariant holds", not bada2, str(bada2))

    # ---- U: left alone, Notes uploads both, the tags live ---------------
    check("U Notes.app was never quit", wn.notes_running())
    up = uploaded_and_live([b, a])
    tb, ob, _ = state(b)
    ta, oa, _ = state(a)
    check("U the plain note uploaded on its own", up[b])
    check("U the image note uploaded on its own", up[a])
    check("U the plain note is as verified", tb == t3 and ob.hashtags == ["#nknend"],
          f"{show(tb)!r} {ob.hashtags}")
    check("U the image note is as verified", ta == ta1 and oa.hashtags == ["#nknimg"],
          f"{show(ta)!r} {oa.hashtags}")
    marked = wn.marked_tags(["#nknend", "#nknimg"])
    check("U no tag marked for deletion", not marked, str(marked))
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
