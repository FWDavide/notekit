"""edit --path native, live, in the sandbox, with Notes.app open.

Writes to the real store, beside the running Notes.app. It creates three notes
in the sandbox folder, writes to nothing else, and trashes all three at the
end. The paste step that makes the image note brings Notes to the front for a
few seconds, as the paste path always does.

  E1  a note holding a tag and a note-link chip (both written natively first),
      read as note.txt and edited: the title line, a line edited with a link
      added, a line deleted, a line added. The text exactly as note.txt says,
      the title follows, the tag, the chip and the new link there
  E2  a second edit straight after: words around the tag, the link taken off
  R1  the working set of E1, now stale, is refused and nothing changes
  R2  a token deleted from note.txt is refused and nothing changes
  P1  a note with an image, made through the paste path, edited natively
      around the image: the image kept
  U   Notes.app was never quit, both notes upload on their own, and no note
      outside the run changed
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

from notekit import chips, decompose, ids, native_ws, ops, protobuf  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
TAG = f"#nkedit{RUN.lower()}"
SCRATCH = Path(f"/tmp/notekit-live-edit-{RUN}")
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


def edited(pk: int, step: str, ws: Path, change, links_wanted=(), links_gone=(),
           title_suffix: str | None = None) -> None:
    source = (ws / "note.txt").read_text(encoding="utf-8")
    new_source = change(source)
    (ws / "note.txt").write_text(new_source, encoding="utf-8")
    want = native_ws.parse(new_source).text
    blob0, o0, chips0 = state(pk)
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "native", "--apply")
    blob1, o1, chips1 = state(pk)
    text1 = protobuf.note_text(blob1)
    urls = {lk.url for lk in protobuf.links(blob1)}
    check(f"{step} exits cleanly", code == 0, f"exit {code}")
    check(f"{step} reported verified", "edited natively and verified" in out)
    check(f"{step} the text exactly as note.txt says", text1 == want)
    check(f"{step} links as edited", all(u in urls for u in links_wanted)
          and not any(u in urls for u in links_gone))
    check(f"{step} tags, chips and images kept",
          o1.hashtags == o0.hashtags and chips1 == chips0
          and o1.referenced_images == o0.referenced_images,
          f"tags {o1.hashtags}, chips {len(chips1)}, images {o1.referenced_images}")
    check(f"{step} every paragraph has one style",
          not native_text_mixed(text1, protobuf.paragraph_styles(blob1)))
    if title_suffix is not None:
        with Store() as store:
            title = store.note_by_pk(pk).title or ""
        check(f"{step} the title follows the first line", title.endswith(title_suffix))
    check(f"{step} nothing lost", o0.regressions(o1) == [], str(o0.regressions(o1)))
    check(f"{step} replica invariant holds", not protobuf.replica_violations(blob1))
    check(f"{step} Notes.app still running", wn.notes_running())


def native_text_mixed(text, styles):
    from notekit import native_text

    return native_text.mixed_paragraphs(text, styles)


def refused(pk: int, step: str, ws: Path, why: str) -> None:
    blob0 = state(pk)[0]
    code, out = cli("edit", f"p{pk}", "--from", str(ws), "--path", "native", "--apply")
    check(f"{step} refused", code == 2 and why in out, f"exit {code}")
    check(f"{step} the note unchanged", state(pk)[0] == blob0)


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}", flush=True)
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()

    t = create_plain(f"live_edit_T {RUN}", ["the note the chip opens"])
    with Store() as store:
        target = store.note_identifier(t).upper()
    a = create_plain(f"live_edit_A {RUN}", ["Type: WHERE-TAG", "see WHERE-LINK here",
                                             "a plain line to edit", "a line to delete",
                                             "the last line"])
    ws = SCRATCH / "a-ws"
    cli("read", "--format", "html", f"p{a}", "--out", str(ws), "--force")
    body = (ws / "body.html").read_text(encoding="utf-8")
    body = body.replace("WHERE-TAG", f'<img data-notekit-tag="{TAG}">')
    body = body.replace("WHERE-LINK", f'<img data-notekit-link="{target}">')
    (ws / "body.html").write_text(body, encoding="utf-8")
    code, out = cli("edit", "--path", "headless", f"p{a}", "--from", str(ws), "--apply")
    _, oa, ca = state(a)
    check("setup: tag and chip written natively", code == 0 and oa.hashtags == [TAG]
          and ca == [target], f"exit {code}, tags {oa.hashtags}, chips {ca}")

    e1 = read_native(a, "e1")
    check("E0 note.txt holds both tokens",
          (e1 / "note.txt").read_text(encoding="utf-8").count(native_ws.OPEN) == 2)

    def change1(s: str) -> str:
        lines = s.split("\n")
        lines[0] += " edited"
        lines = [ln for ln in lines if ln != "a line to delete"]
        lines = [("a plain line, edited, with [a link](https://example.com/e1)"
                  if ln == "a plain line to edit" else ln) for ln in lines]
        return "\n".join(lines).rstrip("\n") + "\na line added at the end"

    edited(a, "E1", e1, change1, links_wanted=["https://example.com/e1"],
           title_suffix=" edited")

    e2 = read_native(a, "e2")

    def change2(s: str) -> str:
        s = s.replace("Type: ", "Kind of: ", 1)
        return s.replace("[a link](https://example.com/e1)", "no link now")

    edited(a, "E2", e2, change2, links_gone=["https://example.com/e1"])

    refused(a, "R1", e1, "changed since")
    r2 = read_native(a, "r2")
    text = (r2 / "note.txt").read_text(encoding="utf-8")
    start = text.index(native_ws.OPEN)
    (r2 / "note.txt").write_text(text[:start] + text[text.index(native_ws.CLOSE) + 1:],
                                 encoding="utf-8")
    refused(a, "R2", r2, "once and in order")

    png = write_png(SCRATCH / "p.png")
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title_p = f"live_edit_P {RUN}"
    html = (f"<div>{title_p}</div><div>A line of body text.</div>"
            f'<div><img src="data:image/png;base64,{data}"></div><div>after the image</div>')
    decompose.write_working_set(SCRATCH / "build-p", html, {}, [])
    code, out = cli("create", "--folder", SANDBOX, "--from", str(SCRATCH / "build-p"),
                    "--path", "paste", "--apply")
    if code != 0 or "NOT yet verified" in out:
        check("P created through the paste path", False, out.strip().splitlines()[-1])
        return finish()
    p = wait_for(title_p)
    made.append(p)
    p1 = read_native(p, "p1")
    edited(p, "P1", p1, lambda s: s.replace("after the image", "after the [image](https://example.com/p1), edited")
           .replace("A line of body text.", "A line of body text, edited."),
           links_wanted=["https://example.com/p1"])

    check("U Notes.app was never quit", wn.notes_running())
    started = time.time()
    deadline = started + 600
    while time.time() < deadline and any(wn.needs_push(pk) for pk in (a, p)):
        time.sleep(3)
    waited = f"after {time.time() - started:.0f}s"
    check("U the tagged and linked note uploaded on its own", wn.needs_push(a) is False, waited)
    check("U the image note uploaded on its own", wn.needs_push(p) is False, waited)
    check("U the tag live", not wn.marked_tags([TAG]))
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
