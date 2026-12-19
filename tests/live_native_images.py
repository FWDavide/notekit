"""Images through the native path, live, in the sandbox, with Notes.app open.

Writes to the real store, beside the running Notes.app. It creates one note in
the sandbox folder, writes to nothing else, and trashes it at the end. The
images' media files go where Notes keeps any image of the account.

  I1  append --image: a PNG on a line of its own after a line of text, bound,
      its media file on disk, the text exactly as planned
  I2  through note.txt: a second image added with a token on its own line and
      the first image's token deleted, in one save; the first is marked for
      deletion, not purged
  R1  a new image token beside text on one line is refused, nothing changes
  P   whether Notes made preview images for the new images (reported, not
      counted)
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

from notekit import chips, ids, ops, protobuf  # noqa: E402
from notekit import write_native as wn  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
RUN = "".join(random.choices(string.ascii_uppercase, k=4))
SCRATCH = Path(f"/tmp/notekit-live-images-{RUN}")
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


def png(path: Path, rgb: tuple[int, int, int]) -> Path:
    import struct
    import zlib

    w = h = 64
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def attachment_row(identifier: str) -> dict:
    with Store() as store:
        row = store.conn.execute(
            "SELECT a.ZMARKEDFORDELETION AS marked, a.ZTYPEUTI AS uti, "
            "a.ZPREVIEWUPDATEDATE AS previewed, m.ZIDENTIFIER AS media, "
            "m.ZFILENAME AS filename, acc.ZIDENTIFIER AS account "
            "FROM ZICCLOUDSYNCINGOBJECT a "
            "LEFT JOIN ZICCLOUDSYNCINGOBJECT m ON m.Z_PK = a.ZMEDIA "
            "LEFT JOIN ZICCLOUDSYNCINGOBJECT acc ON acc.Z_PK = a.ZACCOUNT2 "
            "WHERE a.ZIDENTIFIER = ?", (identifier.upper(),)).fetchone()
    return dict(row) if row else {}


def media_on_disk(row: dict) -> bool:
    root = Path.home() / "Library/Group Containers/group.com.apple.notes"
    if not row.get("media"):
        return False
    hits = list(root.glob(f"Accounts/*/Media/{row['media']}/**/*"))
    return any(p.is_file() for p in hits)


def main() -> int:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    ops.ensure_folder(SANDBOX)
    print(f"run {RUN}", flush=True)
    if not wn.notes_running():
        subprocess.run(["open", "-g", "-j", "-b", "com.apple.Notes"], check=False)
        time.sleep(5)
    check("setup: Notes.app is running", wn.notes_running())
    fence = fingerprint()
    a = create_plain(f"live_images_A {RUN}", ["a plain line", "the end"])

    red = png(SCRATCH / "red.png", (220, 30, 30))
    blue = png(SCRATCH / "blue.png", (30, 30, 220))
    addition = SCRATCH / "i1.html"
    addition.write_text("<div>an image below</div>", encoding="utf-8")
    blob0, o0, _ = state(a)
    code, out = cli("append", f"p{a}", "--from", str(addition), "--image", str(red),
                    "--path", "native", "--apply")
    blob1, o1, _ = state(a)
    text1 = protobuf.note_text(blob1)
    check("I1 exits cleanly", code == 0, f"exit {code}")
    check("I1 reported verified", "appended natively and verified" in out)
    check("I1 the text exactly as planned",
          text1 == protobuf.note_text(blob0) + "an image below\n" + OBJ + "\n"
          or text1 == protobuf.note_text(blob0) + "\nan image below\n" + OBJ + "\n")
    runs = protobuf.attachment_runs(blob1)
    first = runs[-1] if runs else None
    check("I1 one image, a PNG", len(runs) == 1 and first.uti == "public.png",
          str([r.uti for r in runs]))
    row = attachment_row(first.identifier) if first else {}
    check("I1 its media file is on disk", media_on_disk(row))
    check("I1 one more image for the oracle", o1.referenced_images == o0.referenced_images + 1)
    check("I1 replica invariant holds", not protobuf.replica_violations(blob1))
    check("I1 Notes.app still running", wn.notes_running())

    ws = read_native(a, "i2")
    source = (ws / "note.txt").read_text(encoding="utf-8")
    (ws / "blue.png").write_bytes(blue.read_bytes())
    lines = source.split("\n")
    lines = [ln for ln in lines if not ln.startswith("\u27e6image 1")]
    at = lines.index("a plain line") + 1
    lines.insert(at, "\u27e6image + blue.png\u27e7")
    (ws / "note.txt").write_text("\n".join(lines), encoding="utf-8")
    code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "native", "--apply")
    blob2, o2, _ = state(a)
    runs2 = protobuf.attachment_runs(blob2)
    check("I2 exits cleanly", code == 0, f"exit {code}")
    check("I2 reported verified", "edited natively and verified" in out)
    check("I2 one image still, a new one",
          len(runs2) == 1 and first is not None and runs2[0].identifier != first.identifier,
          str([r.identifier[:8] for r in runs2]))
    text2 = protobuf.note_text(blob2)
    check("I2 the new image on its own line after the plain line",
          f"a plain line\n{OBJ}\n" in text2)
    gone = attachment_row(first.identifier) if first else {}
    check("I2 the first image marked for deletion, kept", gone.get("marked") == 1, str(gone))
    new_row = attachment_row(runs2[0].identifier) if runs2 else {}
    check("I2 the new image's media file is on disk", media_on_disk(new_row))
    check("I2 replica invariant holds", not protobuf.replica_violations(blob2))

    ws = read_native(a, "r1")
    source = (ws / "note.txt").read_text(encoding="utf-8")
    (ws / "note.txt").write_text(source.replace("a plain line",
                                                f"a plain line \u27e6image + {red}\u27e7"),
                                 encoding="utf-8")
    code, out = cli("edit", f"p{a}", "--from", str(ws), "--path", "native", "--apply")
    check("R1 an image beside text refused", code == 2 and "line of its own" in out,
          f"exit {code}")
    check("R1 the note unchanged", state(a)[0] == blob2)

    started = time.time()
    previewed = False
    while time.time() - started < 60 and not previewed:
        previewed = bool(attachment_row(runs2[0].identifier).get("previewed")) if runs2 else False
        time.sleep(3)
    print(f"  [INFO] P Notes made previews for the new image: {previewed} after "
          f"{time.time() - started:.0f}s (reported, not counted)", flush=True)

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
