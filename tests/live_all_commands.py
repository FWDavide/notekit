"""Live exercise of every write command, in the sandbox folder only.

Each command is checked for the property that actually matters, not just for a
zero exit code. The recurring property is that links survive, because losing
them is silent and is the failure this whole tool exists to prevent.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notekit import ids, ops, protobuf  # noqa: E402
from notekit.db import Store  # noqa: E402

NOTEKIT = str(Path(__file__).resolve().parent.parent / ".venv/bin/notekit")
SANDBOX = "⚙︎ Notekit Sandbox"
TITLE = "all_commands_probe"

BODY = (
    f"<div><h1>{TITLE}</h1></div>"
    "<div>First body line.</div>"
    '<div><a href="https://example.com/a">https://example.com/a</a></div>'
    '<div><a href="https://example.test/b?x=1&amp;y=2">https://example.test/b?x=1&amp;y=2</a></div>'
    "<div>Tom &amp; Jerry 🔱 éàü</div>"
)
ADDITION = (
    "<div>Appended line.</div>"
    '<div><a href="https://example.test/c">https://example.test/c</a></div>'
)

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([NOTEKIT, *args], capture_output=True, text=True)


def state(pk: int):
    with Store() as store:
        note = store.note_by_pk(pk)
        blob = store.body_blob(pk)
        folders = store.folders()
        return (
            note.title,
            store.folder_path(folders, note.folder_pk),
            {l.url.rstrip("h") for l in protobuf.links(blob)} if blob else set(),
            protobuf.note_text(blob) if blob else "",
        )


def main() -> int:
    ops.ensure_folder(SANDBOX)
    src = Path("/tmp/notekit-all.html")
    src.write_text(BODY, encoding="utf-8")

    made: list[str] = []
    try:
        # ---- create ----
        proc = run("create", "--path", "headless", "--folder", SANDBOX, "--from", str(src), "--apply")
        check("create exits 0", proc.returncode == 0, proc.stderr.strip()[:80])
        time.sleep(2.5)
        with Store() as store:
            note = next((n for n in store.live_notes() if n.title == TITLE), None)
            pk = note.pk if note else None
            uuid = ids.store_uuid(store)
        check("create made the note", pk is not None)
        if pk is None:
            return 1
        made.append(ids.applescript_id(uuid, pk))

        _, _, links0, text0 = state(pk)
        check("create kept 2 links", len(links0) == 2, f"{sorted(links0)}")
        check("create kept ampersand text", "Tom & Jerry" in text0)
        check("create kept unicode", "🔱" in text0 and "éàü" in text0)

        # ---- append ----
        add = Path("/tmp/notekit-add.html")
        add.write_text(ADDITION, encoding="utf-8")
        proc = run("append", "--path", "headless", f"p{pk}", "--from", str(add), "--apply")
        check("append exits 0", proc.returncode == 0, proc.stdout.strip()[-70:])
        time.sleep(2.5)
        _, _, links1, text1 = state(pk)
        check("append kept the original links", links0 <= links1,
              f"lost {sorted(links0 - links1)}")
        check("append added its text", "Appended line." in text1)
        check("append added its link", len(links1) == 3, f"{len(links1)} links")

        # ---- rename ----
        proc = run("rename", "--path", "headless", f"p{pk}", "--title", "renamed_probe", "--apply")
        check("rename exits 0", proc.returncode == 0, proc.stdout.strip()[-70:])
        time.sleep(2.5)
        title2, _, links2, _ = state(pk)
        check("rename changed the title", title2 == "renamed_probe", f"{title2!r}")
        check("rename kept the links", links1 <= links2,
              f"lost {sorted(links1 - links2)}")

        # ---- copy ----
        proc = run("copy", f"p{pk}", "--to", SANDBOX, "--title", "copied_probe",
                   "--apply")
        check("copy exits 0", proc.returncode == 0, proc.stdout.strip()[-70:])
        time.sleep(2.5)
        with Store() as store:
            copy = next(
                (n for n in store.live_notes() if n.title == "copied_probe"), None
            )
        check("copy made a second note", copy is not None)
        if copy is not None:
            made.append(ids.applescript_id(uuid, copy.pk))
            _, _, clinks, _ = state(copy.pk)
            check("copy kept every link", clinks == links2,
                  f"{len(clinks)} vs {len(links2)}")

        # ---- move ----
        proc = run("move", f"p{pk}", "--to", "IMBOX")
        check("move dry run does not move", proc.returncode == 0
              and state(pk)[1].endswith("Notekit Sandbox"))

        # ---- trash ----
        proc = run("trash", f"p{pk}", "--apply")
        check("trash exits 0", proc.returncode == 0, proc.stdout.strip()[-60:])
        time.sleep(2.5)
        with Store() as store:
            folders = store.folders()
            row = store.conn.execute(
                "SELECT ZFOLDER FROM ZICCLOUDSYNCINGOBJECT WHERE Z_PK = ?", (pk,)
            ).fetchone()
            where = folders.get(row["ZFOLDER"]) if row else None
        check("trash lands in Recently Deleted",
              where is not None and where.name == "Recently Deleted",
              where.name if where else "?")
    finally:
        for note_id in made:
            try:
                ops.trash(note_id)
            except Exception:  # noqa: BLE001
                pass
        print(f"\n  cleaned up {len(made)} probe note(s)")

    failed = [r for r in results if not r[1]]
    print()
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
