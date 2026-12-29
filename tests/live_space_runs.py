"""Runs of spaces survive a no-op edit, live, in the sandbox.

Writes to the real store, with Notes.app open. It creates two notes in the
sandbox folder, writes to nothing else, and trashes both at the end. The paste
step brings Notes to the front for a few seconds, as the paste path always does.

  H   a text-only note holding a double and a triple space, read and written
      back unchanged on the headless path: the text identical
  P   a note with an image and the same spaces, through the paste path: the
      text identical, the image kept
  U   no note outside the run changed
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

from notekit import decompose, ids, ops, protobuf  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-spaces-{RUN}")
LINE = "two  spaces and three   here"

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


def text_of(pk: int) -> str:
    with Store() as store:
        blob = store.body_blob(pk)
    return protobuf.note_text(blob) if blob else ""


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


def noop(pk: int, label: str, *extra: str) -> tuple[int, str]:
    ws = SCRATCH / label
    code, out = cli("read", "--format", "html", f"p{pk}", "--out", str(ws), "--force")
    if code != 0:
        raise RuntimeError(f"read failed: {out}")
    return cli("edit", "--path", "headless", f"p{pk}", "--from", str(ws), *extra, "--apply")


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}", flush=True)
    fence = fingerprint()

    title = f"live_spaces_H {RUN}"
    src = SCRATCH / "h.html"
    src.write_text(f'<div>{title}</div><div><span style="white-space: pre-wrap">{LINE}'
                   f"</span></div><div>end</div>", encoding="utf-8")
    ops.create(SANDBOX, str(src))
    h = wait_for(title)
    made.append(h)
    before = text_of(h)
    check("H setup holds the runs of spaces", LINE in before)
    code, out = noop(h, "h")
    after = text_of(h)
    check("H no-op exits cleanly", code == 0, f"exit {code}")
    check("H identical text", after == before,
          "" if after == before else f"{before!r} -> {after!r}")

    png = write_png(SCRATCH / "p.png")
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    title_p = f"live_spaces_P {RUN}"
    html = (f"<div>{title_p}</div>"
            f'<div><span style="white-space: pre-wrap">{LINE}</span></div>'
            f'<div><img src="data:image/png;base64,{data}"></div><div>end</div>')
    decompose.write_working_set(SCRATCH / "build-p", html, {}, [])
    code, out = cli("create", "--folder", SANDBOX, "--from", str(SCRATCH / "build-p"),
                    "--path", "paste", "--apply")
    if code != 0 or "NOT yet verified" in out:
        check("P created through the paste path", False, out.strip().splitlines()[-1])
        return finish(fence)
    p = wait_for(title_p)
    made.append(p)
    before = text_of(p)
    check("P setup holds the runs of spaces", LINE in before)
    code, out = noop(p, "p", "--path", "paste")
    after = text_of(p)
    with Store() as store:
        images = measure(store, store.note_by_pk(p)).referenced_images
    check("P no-op exits cleanly", code == 0, f"exit {code}")
    check("P identical text", after == before,
          "" if after == before else f"{before!r} -> {after!r}")
    check("P image kept", images == 1, f"images {images}")
    return finish(fence)


def finish(fence: dict[int, str] | None = None) -> int:
    if fence is not None:
        after = fingerprint()
        changed = sorted(pk for pk in fence if after.get(pk) != fence[pk])
        check("U no note outside the run changed", not changed, f"changed: {changed}")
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
