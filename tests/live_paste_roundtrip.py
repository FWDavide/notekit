"""Does the paste path preserve what a body write destroys?

Built as a direct comparison. The same note content goes through both paths and
the oracle is read after each. The headless path is expected to lose the image;
the paste path is expected to keep it. If the paste path does not clearly win
here, it is not worth its cost and should not exist.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notekit import ops, osa, protobuf  # noqa: E402
from notekit import write_paste as wp  # noqa: E402
from notekit.db import Store  # noqa: E402
from notekit.oracle import measure  # noqa: E402
from tests.fixture import write_png  # noqa: E402

SANDBOX = "⚙︎ Notekit Sandbox"
IMAGE = str(write_png(Path("/tmp/notekit-fixture.png")))
SCRATCH = Path("/tmp/notekit-paste")

ADD_ATTACHMENT = """
on run argv
    tell application "Notes"
        set n to note id (item 1 of argv)
        make new attachment at n with data (POSIX file (item 2 of argv))
    end tell
    return "ok"
end run
"""

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def state(pk: int):
    with Store() as store:
        note = store.note_by_pk(pk)
        o = measure(store, note)
        blob = store.body_blob(pk)
        return o, protobuf.note_text(blob) if blob else ""


def build_note(title: str) -> tuple[str, int]:
    html = (
        f"<div><h1>{title}</h1></div>"
        "<div>A line of body text.</div>"
        '<div><a href="https://example.com/p">https://example.com/p</a></div>'
        "<div>MARKER-BEFORE</div>"
    )
    src = SCRATCH / f"{title}.html"
    src.write_text(html, encoding="utf-8")
    note_id = ops.create(SANDBOX, str(src))
    osa.run(ADD_ATTACHMENT, [note_id, IMAGE])
    time.sleep(3)
    with Store() as store:
        pk = next(n for n in store.live_notes() if n.title == title).pk
    return note_id, pk


def body_of(note_id: str, name: str) -> str:
    path = SCRATCH / f"{name}-body.html"
    osa.dump_body(note_id, path)
    return path.read_text(encoding="utf-8", errors="replace")


def main() -> int:
    SCRATCH.mkdir(exist_ok=True)
    ops.ensure_folder(SANDBOX)
    made: list[str] = []

    try:
        # ---- control: what a headless set body does to an image ----
        ctl_id, ctl_pk = build_note("paste_control")
        made.append(ctl_id)
        before, _ = state(ctl_pk)
        check("control note has 1 image", before.images == 1, f"{before.images}")

        body = body_of(ctl_id, "control").replace("MARKER-BEFORE", "MARKER-AFTER")
        edited = SCRATCH / "control-edit.html"
        edited.write_text(body, encoding="utf-8")
        osa.run(
            'on run argv\nset b to (read (POSIX file (item 2 of argv)) as «class utf8»)\n'
            'tell application "Notes"\nset body of note id (item 1 of argv) to b\n'
            'end tell\nreturn "ok"\nend run',
            [ctl_id, str(edited)],
        )
        time.sleep(3)
        after_ctl, text_ctl = state(ctl_pk)
        # The attachment ROW survives a headless write, so counting rows shows
        # no loss. What is lost is the anchor: the image stops being referenced
        # by the body, so it no longer appears in the note. The oracle counts
        # body-referenced attachments for exactly this reason.
        check(
            "headless write drops the image from the body",
            after_ctl.referenced_images < before.referenced_images,
            f"referenced images {before.referenced_images} -> "
            f"{after_ctl.referenced_images} (rows {before.images} -> "
            f"{after_ctl.images}, so counting rows would show no loss)",
        )

        # ---- the paste path on an identical note ----
        pst_id, pst_pk = build_note("paste_subject")
        made.append(pst_id)
        before_p, text_p = state(pst_pk)
        check("subject note has 1 image", before_p.images == 1, f"{before_p.images}")
        check("subject note has 1 link", before_p.anchors >= 1, f"anchors {before_p.anchors}")

        raw_body = body_of(pst_id, "subject").replace("MARKER-BEFORE", "MARKER-AFTER")

        bare = wp.convert_html_string(raw_body, SCRATCH)
        check(
            "raw body converts with NO links (the read channel stripped them)",
            bare["links"] == 0,
            str(bare),
        )

        with Store() as store:
            new_body, missed = wp.prepare_body(store, pst_pk, raw_body)
        check("link restoration located every link", not missed, f"{len(missed)} missed")

        summary = wp.convert_html_string(new_body, SCRATCH)
        check(
            "conversion carries the image bytes",
            summary["attachments_with_bytes"] >= 1,
            str(summary),
        )
        check(
            "conversion carries the links back",
            summary["links"] >= 1,
            f"links {bare['links']} -> {summary['links']}",
        )

        # ---- the negative control: wrong target must refuse ----
        try:
            wp.paste_into(pst_id, new_body, "COMPLETELY DIFFERENT TEXT THAT IS NOT THIS NOTE", SCRATCH)
            check("wrong-target paste is refused", False, "it went ahead")
        except wp.PasteError as exc:
            check(
                "wrong-target paste is refused",
                "not the note being written" in str(exc),
                str(exc)[:70],
            )

        # ---- the real paste ----
        payload = wp.paste_into(pst_id, new_body, text_p, SCRATCH)
        time.sleep(3)
        after_p, text_after = state(pst_pk)
        check("paste reported success", payload.get("pasted") is True)
        check("paste applied the edit", "MARKER-AFTER" in text_after,
              text_after.replace("\n", " | ")[:70])
        check(
            "paste kept the links",
            after_p.note_links >= before_p.note_links,
            f"{before_p.note_links} -> {after_p.note_links}",
        )
        check(
            "paste did not duplicate the anchors",
            after_p.anchors == before_p.anchors,
            f"anchors {before_p.anchors} -> {after_p.anchors}",
        )
        check(
            "paste KEPT the image in the body",
            after_p.referenced_images >= before_p.referenced_images,
            f"referenced images {before_p.referenced_images} -> "
            f"{after_p.referenced_images}",
        )
        check("pasteboard was restored", payload.get("pasteboard_restored") is True)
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
