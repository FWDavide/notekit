"""View As sizes put back natively, live, in the sandbox, with Notes.app left open.

Writes to the real store. Every edit here pastes into the run's note, which
brings Notes to the front for a few seconds and leaves the note there, then
finishes natively beside the running Notes.app, which uploads
the change on its own. It creates one note in the sandbox folder and writes to nothing else,
and checks after every step that no size or note setting outside that note
changed, naming each row that differs. It stops at the first step that fails,
and keeps its transcript whatever stops it. The note is left in place for a look
on a second device; trash it with `live_native_sizes.py trash RUN` afterwards.
Every edit leaves out `--finish`, so it runs the default route.

  Z1  a size set on purpose: image 1 asked Small through its placeholder
  Z2  a no-op edit keeps image 1 Small and image 2 Large, on new attachments
  Z3  a tag and a size in one write: a tag added, image 2 asked Small
  Z4  a size taken off on purpose: image 1's attribute removed, so it follows
      the note's setting, Large; the tag and image 2 kept
  Z5  a forced regression (image 2 deleted) rolls back through paste and
      native, with the text, the tag and both sizes put back
  U   Notes.app was never quit, and the note and both sizes upload on their
      own within five minutes, as verified, with the tag live
"""

from __future__ import annotations

import base64
import json
import random
import string
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notekit import decompose, ids, ops, protobuf, sizes  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-sizes-{RUN}")
OBJ = protobuf.OBJECT_REPLACEMENT

results: list[tuple[str, bool, str]] = []
transcript: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    line = f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else "")
    print(line)
    transcript.append(line)


def cli(*args: str) -> tuple[int, str]:
    proc = subprocess.run([NOTEKIT, *args], capture_output=True, text=True)
    out = proc.stdout + proc.stderr
    transcript.append(f"\n$ notekit {' '.join(args)}\n{out.rstrip()}")
    return proc.returncode, out


def outside(pk: int) -> dict[int, tuple[str, object]]:
    """Every size and note setting outside the run's note, row by row."""
    with Store() as store:
        rows = store.conn.execute(
            """
            SELECT Z_PK, ZMERGEABLEPREFERREDVIEWSIZE, ZATTACHMENTVIEWTYPE
              FROM ZICCLOUDSYNCINGOBJECT
             WHERE (ZMERGEABLEPREFERREDVIEWSIZE IS NOT NULL OR ZATTACHMENTVIEWTYPE IS NOT NULL)
               AND Z_PK != ? AND (ZNOTE IS NULL OR ZNOTE != ?)
             ORDER BY Z_PK
            """,
            (pk, pk),
        ).fetchall()
    return {r[0]: ((r[1] or b"").hex(), r[2]) for r in rows}


#: Rows outside the note that Notes had already marked for deletion when the
#: fence was taken. Notes purges such rows on its own, and a relaunch sets that
#: off: a run once failed Z1 because three orphaned images of another note,
#: marked for deletion hours before the run, vanished when Notes relaunched.
doomed: set[int] = set()


def marked_outside(pk: int) -> set[int]:
    """The rows `outside` fences that Notes has already marked for deletion."""
    with Store() as store:
        rows = store.conn.execute(
            """
            SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT
             WHERE (ZMERGEABLEPREFERREDVIEWSIZE IS NOT NULL OR ZATTACHMENTVIEWTYPE IS NOT NULL)
               AND ZMARKEDFORDELETION = 1
               AND Z_PK != ? AND (ZNOTE IS NULL OR ZNOTE != ?)
            """,
            (pk, pk),
        ).fetchall()
    return {r[0] for r in rows}


def purged(fence: dict) -> None:
    """Take out of the fence each doomed row that is now gone from the store.

    Only a row already marked for deletion before the run, and now absent
    altogether, counts as Notes' own purge. Anything else that differs, a doomed
    row whose size changed included, is still a change.
    """
    with Store() as store:
        for key in sorted(doomed & set(fence)):
            if store.conn.execute("SELECT 1 FROM ZICCLOUDSYNCINGOBJECT WHERE Z_PK = ?",
                                  (key,)).fetchone() is None:
                del fence[key]
                doomed.discard(key)
                line = f"    purged by Notes: p{key}, marked for deletion before the run"
                print(line)
                transcript.append(line)


def _describe(pk: int, was, now) -> str:
    """One differing row: what it is and where it sits, no note text."""
    with Store() as store:
        row = store.conn.execute(
            """
            SELECT e.Z_NAME, o.ZNOTE, o.ZMARKEDFORDELETION, f.ZTITLE2
              FROM ZICCLOUDSYNCINGOBJECT o
              LEFT JOIN Z_PRIMARYKEY e ON e.Z_ENT = o.Z_ENT
              LEFT JOIN ZICCLOUDSYNCINGOBJECT n ON n.Z_PK = IFNULL(o.ZNOTE, o.Z_PK)
              LEFT JOIN ZICCLOUDSYNCINGOBJECT f ON f.Z_PK = n.ZFOLDER
             WHERE o.Z_PK = ?
            """,
            (pk,),
        ).fetchone()
    where = "row gone" if row is None else (
        f"{row[0]}, note p{row[1]}, deleted {row[2]}, folder {row[3]!r}")
    return f"p{pk} {where}: {was} -> {now}"


def fenced(pk: int, fence: dict, step: str) -> None:
    """Check nothing outside the note changed, naming any row that did.

    A row that differs and is back within ten seconds was a passing state while
    Notes saved or relaunched, and is reported as such; one still different
    then is a change. A row Notes purged, having marked it for deletion before
    the run, leaves the fence and is not a change (see `doomed`).
    """
    purged(fence)
    now = outside(pk)
    if now == fence:
        check(f"{step} nothing outside the note changed", True)
        return
    for key in sorted(set(fence) | set(now)):
        if fence.get(key) != now.get(key):
            line = "    differs: " + _describe(key, fence.get(key), now.get(key))
            print(line)
            transcript.append(line)
    time.sleep(10)
    purged(fence)
    later = outside(pk)
    if later == fence:
        check(f"{step} nothing outside the note changed", True,
              "a passing difference, gone ten seconds later")
    else:
        for key in sorted(set(fence) | set(later)):
            if fence.get(key) != later.get(key):
                line = "    still differs: " + _describe(key, fence.get(key), later.get(key))
                print(line)
                transcript.append(line)
        check(f"{step} nothing outside the note changed", False)


class Stop(Exception):
    """A step failed: the next would edit from a state it did not expect."""


def step_done(step: str) -> None:
    failed = [name for name, ok, _ in results if not ok and name.startswith(step)]
    if failed:
        raise Stop(f"{step} failed, stopping before the next step")


def state(pk: int):
    """Text, tags, and each image's (identifier, displayed size, own size)."""
    with Store() as store:
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk)
        found = sizes.located(note, blob)
        from notekit.oracle import measure

        return (protobuf.note_text(blob) if blob else "", measure(store, note).hashtags,
                [(s.identifier, s.size, s.own) for s in found if s.kind == "image"],
                protobuf.replica_violations(blob) if blob else [])


def wait_for(title: str, timeout: float = 40) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with Store() as store:
            for n in store.live_notes():
                if n.title == title and store.body_blob(n.pk):
                    if sum(1 for a in n.attachments if a.is_image) >= 2:
                        return n.pk
        time.sleep(1)
    raise RuntimeError(f"{title!r} never reached the database with its images")


def read(pk: int, label: str) -> Path:
    out = SCRATCH / label
    code, text = cli("read", "--format", "html", f"p{pk}", "--out", str(out), "--force")
    if code != 0:
        raise RuntimeError(f"read failed: {text}")
    return out


def edit_body(ws: Path, old: str, new: str) -> None:
    body = (ws / "body.html").read_text(encoding="utf-8")
    if body.count(old) != 1:
        raise RuntimeError(f"{old!r} is in {ws}/body.html {body.count(old)} time(s)")
    (ws / "body.html").write_text(body.replace(old, new, 1), encoding="utf-8")


def sizes_of(images) -> list[str]:
    return [size for _, size, _ in images]


def main() -> int:
    """Every step in order; returns the run's note."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}")
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    png = write_png(SCRATCH / "image.png", width=900, height=600)
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title = f"live_native_sizes {RUN}"
    img = f'<div><img src="data:image/png;base64,{data}"></div>'
    html = (f"<div>{title}</div><div>first image below</div>{img}"
            f"<div>second image below</div>{img}<div>end WHERE-TAG</div>")
    decompose.write_working_set(SCRATCH / "build", html, {}, [])
    code, out = cli("create", "--folder", SANDBOX, "--from", str(SCRATCH / "build"),
                    "--path", "paste", "--apply")
    if code != 0:
        check("created through the paste path", False, out.strip().splitlines()[-1])
        raise Stop("the note could not be created")
    pk = wait_for(title)
    (SCRATCH / "run.json").write_text(json.dumps({"run": RUN, "pk": pk, "title": title}),
                                      encoding="utf-8")
    print(f"note p{pk}")
    fence = outside(pk)
    doomed.update(marked_outside(pk))
    print(f"fenced {len(fence)} rows outside the note, {len(doomed)} already marked for deletion")
    _, _, images0, _ = state(pk)
    check("created with two Large images", sizes_of(images0) == ["large", "large"],
          str(sizes_of(images0)))
    step_done("created")

    # Z1: a size set on purpose
    ws = read(pk, "z1")
    edit_body(ws, '<img data-notekit="0">', '<img data-notekit="0" data-notekit-size="small">')
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "paste", "--apply")
    t1, tags1, images1, bad1 = state(pk)
    check("Z1 exits cleanly", code == 0, f"exit {code}")
    check("Z1 image 1 Small, image 2 Large", sizes_of(images1) == ["small", "large"],
          str(sizes_of(images1)))
    check("Z1 reported as set and verified", "1 size(s) set natively and verified" in out)
    check("Z1 upload reported", "uploaded: iCloud" in out or "upload pending" in out)
    check("Z1 Notes.app still running", wn.notes_running())
    fenced(pk, fence, "Z1")
    step_done("Z1")

    # Z2: a no-op keeps both, on new attachments
    ws = read(pk, "z2")
    marked = (ws / "body.html").read_text(encoding="utf-8").count('data-notekit-size="small"')
    check("Z2 read marks image 1 only", marked == 1, f"{marked} marked")
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "paste", "--apply")
    t2, tags2, images2, bad2 = state(pk)
    check("Z2 exits cleanly", code == 0, f"exit {code}")
    check("Z2 identical text", t2 == t1)
    check("Z2 sizes kept", sizes_of(images2) == ["small", "large"], str(sizes_of(images2)))
    check("Z2 on new attachments", {i for i, _, _ in images2}.isdisjoint({i for i, _, _ in images1}))
    check("Z2 upload reported", "uploaded: iCloud" in out or "upload pending" in out)
    check("Z2 Notes.app still running", wn.notes_running())
    fenced(pk, fence, "Z2")
    step_done("Z2")

    # Z3: a tag and a size in one write
    ws = read(pk, "z3")
    edit_body(ws, "WHERE-TAG", '<img data-notekit-tag="#nksize">')
    edit_body(ws, '<img data-notekit="1">', '<img data-notekit="1" data-notekit-size="small">')
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "paste", "--apply")
    t3, tags3, images3, bad3 = state(pk)
    check("Z3 exits cleanly", code == 0, f"exit {code}")
    check("Z3 planned as one native step", "the tags and View As sizes are written natively" in out)
    check("Z3 the tag is in", tags3 == ["#nksize"], str(tags3))
    check("Z3 both images Small", sizes_of(images3) == ["small", "small"], str(sizes_of(images3)))
    check("Z3 text exactly as asked", t3 == t2.replace("WHERE-TAG", OBJ), repr(t3[-40:]))
    check("Z3 replica invariant holds", not bad3, str(bad3))
    check("Z3 upload reported", "uploaded: iCloud" in out or "upload pending" in out)
    check("Z3 Notes.app still running", wn.notes_running())
    fenced(pk, fence, "Z3")
    step_done("Z3")

    # Z4: a size taken off on purpose
    ws = read(pk, "z4")
    edit_body(ws, '<img data-notekit="0" data-notekit-size="small">', '<img data-notekit="0">')
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "paste", "--apply")
    t4, tags4, images4, bad4 = state(pk)
    check("Z4 exits cleanly", code == 0, f"exit {code}")
    check("Z4 said as a change on purpose", "changing image 1: Small -> Large on purpose" in out)
    check("Z4 image 1 Large, image 2 Small", sizes_of(images4) == ["large", "small"],
          str(sizes_of(images4)))
    check("Z4 the tag kept", tags4 == ["#nksize"], str(tags4))
    check("Z4 text unchanged", t4 == t3)
    fenced(pk, fence, "Z4")
    step_done("Z4")

    # Z5: a forced regression rolls back with sizes put back
    ws = read(pk, "z5")
    edit_body(ws, '<img data-notekit="1" data-notekit-size="small">', "")
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "paste", "--apply")
    t5, tags5, images5, bad5 = state(pk)
    check("Z5 regression detected and rolled back",
          code == 3 and "REGRESSION DETECTED" in out, f"exit {code}")
    check("Z5 rollback verified", "rolled back from" in out and "INCOMPLETE" not in out)
    check("Z5 text back", t5 == t4)
    check("Z5 tag back", tags5 == ["#nksize"], str(tags5))
    check("Z5 sizes back", sizes_of(images5) == ["large", "small"], str(sizes_of(images5)))
    check("Z5 replica invariant holds", not bad5, str(bad5))
    fenced(pk, fence, "Z5")
    step_done("Z5")

    # U: left alone, Notes uploads the note and both sizes
    check("U Notes.app was never quit", wn.notes_running())
    attachments = [i for i, _, _ in images5]
    deadline = time.time() + 300
    while time.time() < deadline and (wn.needs_push(pk) or wn.sizes_pending(attachments)):
        time.sleep(3)
    check("U the note uploaded on its own", wn.needs_push(pk) is False)
    check("U both sizes uploaded", not wn.sizes_pending(attachments),
          str(wn.sizes_pending(attachments)))
    tu, tagsu, imagesu, _ = state(pk)
    check("U as verified", tu == t5 and sizes_of(imagesu) == ["large", "small"],
          str(sizes_of(imagesu)))
    check("U the tag live", tagsu == ["#nksize"] and not wn.marked_tags(["#nksize"]),
          str(tagsu))
    fenced(pk, fence, "U")
    step_done("U")
    return pk


def finish(pk: int | None) -> int:
    (SCRATCH / "transcript.txt").write_text("\n".join(transcript), encoding="utf-8")
    print(f"\n  transcript at {SCRATCH / 'transcript.txt'}")
    if pk is not None:
        print(f"  left in place for the second device: p{pk}, trash it with")
        print(f"  uv run tests/live_native_sizes.py trash {RUN}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


def trash(run: str) -> int:
    meta = json.loads(Path(f"/tmp/notekit-live-sizes-{run}/run.json").read_text(encoding="utf-8"))
    with Store() as store:
        uuid = ids.store_uuid(store)
        note = store.note_by_pk(meta["pk"])
    if note is None or note.title != meta["title"]:
        print(f"p{meta['pk']} is not {meta['title']!r}; nothing trashed")
        return 1
    ops.trash(ids.applescript_id(uuid, meta["pk"]))
    print(f"trashed p{meta['pk']}")
    return 0


def run() -> int:
    """Run the steps, and keep the transcript whatever stops them."""
    pk = None
    try:
        pk = main()
    except Stop as exc:
        print(f"\n  STOPPED: {exc}")
        transcript.append(f"STOPPED: {exc}")
    except Exception as exc:
        print(f"\n  STOPPED on an error: {exc!r}")
        transcript.append(f"STOPPED on an error: {exc!r}")
        check("ran to the end", False, repr(exc))
    finally:
        meta = SCRATCH / "run.json"
        if pk is None and meta.exists():
            pk = json.loads(meta.read_text(encoding="utf-8"))["pk"]
    return finish(pk)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "trash":
        raise SystemExit(trash(sys.argv[2]))
    raise SystemExit(run())
