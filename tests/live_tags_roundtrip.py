"""Do tags survive every edit, and every rollback? Measured in the sandbox.

Run with the worktree's own venv and bridge, and only with the user's go-ahead:
it drives the UI for a few minutes. It creates two notes in the sandbox folder,
writes to nothing else, and trashes both at the end.

Note A holds an image and three tags: one mid-line, one followed by two spaces,
and one at the very end of the note, with no newline after it. Note B holds one tag and nothing else special, so
it used to classify as plain and lose the tag to a headless write.

Both carry a tag followed by two spaces, the shape of a real hub note's
"Type: #hub  ", because a run of spaces is what a body write collapses.

  A1  a no-op edit gives the same text and the same tags
  A2  a text edit elsewhere changes that text and keeps the tags
  A3  a forced regression (the image deleted from the working set) rolls back
      with the text and the tags intact
  A4  deleting a tag placeholder removes that tag, and is not reported as loss
  B1  the tag-only note goes through a headless no-op edit unchanged
  B2  and through a headless text edit with its tag kept
"""

from __future__ import annotations

import base64
import os
import random
import string
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notekit import decompose, ids, ops, protobuf, tags  # noqa: E402
from notekit import write_tags as wtags  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-tags-{RUN}")
OBJ = protobuf.OBJECT_REPLACEMENT

results: list[tuple[str, bool, str]] = []
#: Every note this run creates, registered the moment it exists, so a failure
#: part way through setup still trashes it.
made: list[int] = []
transcript: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    line = f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else "")
    print(line)
    transcript.append(line)


def M(label: str) -> str:
    return f"QZ{RUN}{label}ZQ"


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
        return protobuf.note_text(blob) if blob else "", measure(store, note)


def uuid_of(pk: int) -> str:
    with Store() as store:
        return store.note_identifier(pk)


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


def wait_for_pk(title: str, timeout: float = 30) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with Store() as store:
            for n in store.live_notes():
                if n.title == title and store.body_blob(n.pk):
                    return n.pk
        time.sleep(1)
    raise RuntimeError(f"{title!r} never reached the database")


def settle_text(pk: int, want, timeout: float = 30) -> tuple[str, object]:
    deadline = time.time() + timeout
    while True:
        text, o = state(pk)
        if want(text, o) or time.time() > deadline:
            return text, o
        time.sleep(1)


def build_a() -> int:
    """Note A, through create --path paste, which puts the image mid-note."""
    png = write_png(SCRATCH / "a.png")
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title = f"live_tags_A {RUN}"
    html = (
        f"<div>{title}</div>"
        "<div>A line of body text.</div>"
        f"<div>mid {M('A1')} line</div>"
        f'<div>Type: {M("A3")}<span style="white-space: pre-wrap">  </span></div>'
        f'<div><img src="data:image/png;base64,{data}"></div>'
        "<div>Tom &amp; Jerry, emoji 🔱, accents éàü</div>"
        f"<div>end {M('A2')}</div>"
    )
    decompose.write_working_set(SCRATCH / "build-a", html, {}, [])
    code, out = cli("create", "--folder", SANDBOX, "--from", str(SCRATCH / "build-a"),
                    "--path", "paste", "--apply")
    if code != 0:
        raise RuntimeError(f"create failed: {out}")
    pk = wait_for_pk(title)
    made.append(pk)
    settle_text(pk, lambda t, o: M("A2") in t)
    # The last tag goes in over the marker and whatever newline follows it, so
    # it ends up the very last thing in the note.
    with wtags.screen_handed_back():
        wtags.type_tags(
            uuid_of(pk),
            [(M("A1"), "#nkmid"), (M("A3"), "#nktype"), (M("A2"), "#nkend")],
            no_final_newline=True,
        )
    settle_text(pk, lambda t, o: len(o.hashtags) == 3)
    return pk


def build_b() -> int:
    title = f"live_tags_B {RUN}"
    src = SCRATCH / "b.html"
    src.write_text(
        f"<div>{title}</div>"
        f'<div>plain {M("B1")}<span style="white-space: pre-wrap">  </span>line</div>'
        "<div>last line</div>",
        encoding="utf-8",
    )
    note_id = ops.create(SANDBOX, str(src))
    pk = ids.parse_id(note_id)
    made.append(pk)
    wait_for_pk(title)
    with wtags.screen_handed_back():
        wtags.type_tags(uuid_of(pk), [(M("B1"), "#nkplain")])
    settle_text(pk, lambda t, o: len(o.hashtags) == 1)
    return pk


def main() -> int:
    # This test is what decides whether typing tags back can be switched on,
    # so it runs with it on; the CLI subprocesses inherit the setting.
    os.environ[tags.SWITCH] = "1"
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}")
    try:
        # ---- note A: an image and two tags ----------------------------------
        a = build_a()
        t0, o0 = state(a)
        check("A is set up with an image and three tags",
              o0.referenced_images == 1
              and sorted(o0.hashtags) == ["#nkend", "#nkmid", "#nktype"],
              f"images {o0.referenced_images}, tags {o0.hashtags}")
        check("A's #nktype is followed by two spaces", f"Type: {OBJ}  \n" in t0)
        check("A's last tag is the very end of the note", t0.endswith(OBJ),
              repr(show(t0[-12:])))
        code, out = cli("inspect", f"p{a}")
        check("inspect names both tags", "#nkmid" in out and "#nkend" in out)

        ws = read(a, "a1")
        body = (ws / "body.html").read_text(encoding="utf-8")
        check("read puts every tag in body.html as a placeholder",
              body.count("data-notekit-tag") == 3)
        code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "paste", "--apply")
        t1, o1 = state(a)
        check("A1 no-op edit exits cleanly", code == 0, f"exit {code}")
        check("A1 no-op edit: identical text", t1 == t0,
              "" if t1 == t0 else f"{show(t0)!r} -> {show(t1)!r}")
        check("A1 no-op edit: identical tags", sorted(o1.hashtags) == sorted(o0.hashtags),
              str(o1.hashtags))
        check("A1 no-op edit: image still anchored", o1.referenced_images == 1)

        ws = read(a, "a2")
        edit_body(ws, "A line of body text.", "A changed line of text.")
        code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "paste", "--apply")
        t2, o2 = state(a)
        want2 = t1.replace("A line of body text.", "A changed line of text.")
        check("A2 text edit exits cleanly", code == 0, f"exit {code}")
        check("A2 text edit: only that text changed", t2 == want2,
              "" if t2 == want2 else f"{show(want2)!r} -> {show(t2)!r}")
        check("A2 text edit: tags kept", sorted(o2.hashtags) == sorted(o0.hashtags),
              str(o2.hashtags))

        ws = read(a, "a3")
        edit_body(ws, '<img data-notekit="0">', "")
        code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "paste", "--apply")
        t3, o3 = settle_text(a, lambda t, o: t == t2 and len(o.hashtags) == 3)
        check("A3 forced regression is detected and rolled back",
              code == 3 and "REGRESSION DETECTED" in out, f"exit {code}")
        check("A3 rollback reports text and tags verified",
              "text and tags verified" in out)
        check("A3 after rollback: identical text", t3 == t2,
              "" if t3 == t2 else f"{show(t2)!r} -> {show(t3)!r}")
        check("A3 after rollback: tags intact", sorted(o3.hashtags) == sorted(o0.hashtags),
              str(o3.hashtags))
        check("A3 after rollback: image back", o3.referenced_images == 1)

        ws = read(a, "a4")
        edit_body(ws, '<img data-notekit-tag="#nkmid">', "")
        code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "paste", "--apply")
        t4, o4 = state(a)
        want4 = t3.replace(f"mid {OBJ} line", "mid  line")
        check("A4 deliberate removal exits cleanly", code == 0, f"exit {code}")
        check("A4 deliberate removal: not reported as loss", "tags lost" not in out)
        check("A4 deliberate removal: #nkmid gone, the others kept",
              sorted(o4.hashtags) == ["#nkend", "#nktype"], str(o4.hashtags))
        check("A4 deliberate removal: text lost only the tag", t4 == want4,
              "" if t4 == want4 else f"{show(want4)!r} -> {show(t4)!r}")

        # ---- note B: a tag and nothing else ----------------------------------
        b = build_b()
        tb0, ob0 = state(b)
        code, out = cli("inspect", f"p{b}")
        check("B classifies as tagged, not plain", "class       tagged" in out)
        check("B's tag is followed by two spaces", f"plain {OBJ}  line" in tb0)
        ws = read(b, "b1")
        code, out = cli("edit", "--path", "headless", f"p{b}", "--from", str(ws), "--apply")
        tb1, ob1 = state(b)
        check("B1 headless no-op edit exits cleanly", code == 0, f"exit {code}")
        check("B1 headless no-op edit: identical text", tb1 == tb0,
              "" if tb1 == tb0 else f"{show(tb0)!r} -> {show(tb1)!r}")
        check("B1 headless no-op edit: tag kept", ob1.hashtags == ["#nkplain"],
              str(ob1.hashtags))

        ws = read(b, "b2")
        edit_body(ws, "last line", "final line")
        code, out = cli("edit", "--path", "headless", f"p{b}", "--from", str(ws), "--apply")
        tb2, ob2 = state(b)
        check("B2 headless text edit exits cleanly", code == 0, f"exit {code}")
        check("B2 headless text edit: text changed as asked",
              tb2 == tb1.replace("last line", "final line"))
        check("B2 headless text edit: tag kept", ob2.hashtags == ["#nkplain"],
              str(ob2.hashtags))
    finally:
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
    print()
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
