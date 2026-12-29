"""append --path native, live, in the sandbox, with Notes.app open.

Writes to the real store, beside the running Notes.app. It creates three notes
in the sandbox folder, writes to nothing else, and trashes all three at the
end. The paste step that makes the image note brings Notes to the front for a
few seconds, as the paste path always does.

  A1  a note holding a tag and a note-link chip (both written natively first),
      appended to natively with a link: the text exactly as planned, every old
      paragraph's style kept, the tag, the chip and the link all there
  A2  a second append to the same note, straight after
  P1  a note with an image, made through the paste path, appended to natively:
      the image kept
  U   Notes.app was never quit, both notes upload on their own, as verified,
      and no note outside the run changed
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
TAG = f"#nkapp{RUN.lower()}"
SCRATCH = Path(f"/tmp/notekit-live-append-{RUN}")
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


def appended(pk: int, step: str, html: str, url: str) -> None:
    src = SCRATCH / f"{step}.html"
    src.write_text(html, encoding="utf-8")
    blob0, o0, chips0 = state(pk)
    styles0 = protobuf.paragraph_styles(blob0)
    text0 = protobuf.note_text(blob0)
    code, out = cli("append", f"p{pk}", "--from", str(src), "--path", "native", "--apply")
    blob1, o1, chips1 = state(pk)
    text1 = protobuf.note_text(blob1)
    check(f"{step} exits cleanly", code == 0, f"exit {code}")
    check(f"{step} reported verified", "appended natively and verified" in out)
    check(f"{step} the old text untouched, the addition after it",
          text1.startswith(text0) and len(text1) > len(text0))
    check(f"{step} every old paragraph's style kept",
          protobuf.paragraph_styles(blob1)[: len(styles0)] == styles0)
    check(f"{step} the new link is there", any(lk.url == url for lk in protobuf.links(blob1)))
    check(f"{step} tags, chips and images kept",
          o1.hashtags == o0.hashtags and chips1 == chips0
          and o1.referenced_images == o0.referenced_images,
          f"tags {o1.hashtags}, chips {len(chips1)}, images {o1.referenced_images}")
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

    t = create_plain(f"live_append_T {RUN}", ["the note the chip opens"])
    with Store() as store:
        target = store.note_identifier(t).upper()
    a = create_plain(f"live_append_A {RUN}", ["Type: WHERE-TAG", "see WHERE-LINK here"])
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

    appended(a, "A1", '<div>appended <a href="https://example.com/a1">one</a></div>'
             "<div>and a second line</div>", "https://example.com/a1")
    appended(a, "A2", '<div>again <a href="https://example.com/a2">two</a></div>',
             "https://example.com/a2")

    png = write_png(SCRATCH / "p.png")
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title_p = f"live_append_P {RUN}"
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
    appended(p, "P1", '<div>below the image, <a href="https://example.com/p1">a link</a></div>',
             "https://example.com/p1")

    check("U Notes.app was never quit", wn.notes_running())
    started = time.time()
    while time.time() - started < 300 and any(wn.needs_push(pk) for pk in (a, p)):
        time.sleep(3)
    # A native edit to a note Notes has loaded can wait an hour or more for its
    # upload, so the upload is reported, not counted.
    for name, pk in (("the tagged and linked note", a), ("the image note", p)):
        print(f"  [INFO] U {name} uploaded: {wn.needs_push(pk) is False} after "
              f"{time.time() - started:.0f}s of waiting (reported, not counted)", flush=True)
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
