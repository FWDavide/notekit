"""The rich paste path, for notes a body write would damage.

Used when `edit` cannot go headless: notes holding images, tables, link previews
or internal note-links. It converts the body to rich text with AppKit, puts it on
the pasteboard, and pastes it into the note through the UI, which is the only
route that carries attachments.

Three things make this different from the earlier Safari-based attempt, and each
one addresses a specific reason that attempt was never trusted:

  * **The target is proved, not assumed.** The old script pasted into whichever
    note was frontmost and asked the human to pick it, which is why the drill was
    declined rather than run. Here the note is shown by id, and the editor's own
    text is compared against what the database says that note contains. A
    mismatch sends no keystrokes at all.
  * **No Safari.** AppKit converts the HTML directly, images included. Verified
    on a note carrying several photographs: every image converts with its bytes
    intact.
  * **Rollback uses the same path.** Restoring a rich note with `set body` would
    destroy the images while undoing the edit, so an undo goes back through the
    paste as well.

It still drives the keyboard, so it takes over the screen for a moment and needs
Accessibility permission. That cost is real and is why the headless path is
preferred whenever a note qualifies for it.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import helpers, osa, protobuf, reconstruct, snapshot
from .db import Store

BRIDGE = helpers.find("notekit-bridge")

SHOW_NOTE = """
on run argv
    tell application "Notes"
        activate
        show note id (item 1 of argv)
    end tell
    return "ok"
end run
"""


class PasteError(RuntimeError):
    pass


@dataclass
class PasteResult:
    ok: bool
    detail: dict
    error: str | None = None


def bridge_available() -> bool:
    return BRIDGE.exists()


def _run_bridge(args: list[str]) -> tuple[bool, dict]:
    if not bridge_available():
        raise PasteError(
            helpers.missing("notekit-bridge")
        )
    proc = subprocess.run(
        [str(BRIDGE), *args], capture_output=True, text=True, timeout=120
    )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        raise PasteError(
            f"bridge returned unparseable output: {proc.stdout[:200]!r} "
            f"{proc.stderr[:200]!r}"
        )
    log_bridge(args, payload)
    return payload.get("ok", False), payload


#: Every bridge call, with what came back and without the note's text, so a
#: refusal on screen can be explained afterwards.
LOG = Path.home() / ".notekit" / "logs" / "bridge.log"


def log_bridge(args, payload: dict) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        brief = {k: v for k, v in payload.items() if k not in ("text", "on_screen_prefix")}
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {"at": datetime.now().isoformat(timespec="milliseconds"),
                     "args": [a for a in args], "result": brief},
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        pass


def convert(html_path: Path) -> dict:
    """Check what the HTML becomes before anything is pasted."""
    ok, payload = _run_bridge(["convert", "--html", str(html_path)])
    if not ok:
        raise PasteError(payload.get("error", "conversion failed"))
    return payload


def prepare_body(store: Store, pk: int, body: str) -> tuple[str, list]:
    """Restore the links before converting.

    The paste path reads its body from the same lossy channel everything else
    does, so it arrives with the links already stripped to `<u>` runs. Converting
    that gives rich text with zero links in it, and pasting it would destroy
    every link in the note exactly the way a headless write does. Restoring them
    first is not optional here.
    """
    blob = store.body_blob(pk)
    links = protobuf.links(blob) if blob else []
    text = protobuf.note_text(blob) if blob else ""
    result = reconstruct.restore_links(body, links, text)
    return result.body, result.missed


def convert_html_string(html: str, scratch: Path) -> dict:
    """Convert an in-memory body, for checking before a paste."""
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / "convert-probe.html"
    path.write_text(html, encoding="utf-8")
    return convert(path)


def show(note_id: str, attempts: int = 4, uuid: str | None = None) -> None:
    """Bring the note on screen, and wait until it actually is.

    `show note id` does not reliably open a window when Notes is running with
    all of its windows closed, which is its normal resting state here. A single
    call plus a fixed sleep fails intermittently, so this polls the UI until the
    editor is reachable rather than assuming a delay is long enough.

    Given the note's UUID it opens `applenotes:note/<uuid>` instead, which moves
    the app's own selection where `show note id` does not. The
    target check inside the bridge still decides whether anything is pasted.
    """
    last = "no attempt made"
    for attempt in range(attempts):
        if uuid:
            subprocess.run(["open", f"applenotes:note/{uuid}"], check=False)
        else:
            osa.run(SHOW_NOTE, [note_id])
        time.sleep(1.2 + attempt * 0.8)
        try:
            ok, payload = _run_bridge(["inspect-target"])
        except PasteError as exc:
            last = str(exc)
            continue
        if ok and payload.get("on_screen_length", 0) > 0:
            return
        last = payload.get("error", "editor not reachable")
    raise PasteError(
        f"could not get the note on screen after {attempts} attempts: {last}"
    )


def paste_into(
    note_id: str,
    html: str,
    expected_text: str,
    scratch: Path,
    uuid: str | None = None,
) -> dict:
    """Show the note, prove it is the right one, then paste.

    The verification lives inside the bridge's `paste-into`, not beside it, so
    there is no ordering in which a caller performs the paste while skipping the
    check.
    """
    scratch.mkdir(parents=True, exist_ok=True)
    html_path = scratch / "paste-body.html"
    expect_path = scratch / "paste-expect.txt"
    html_path.write_text(html, encoding="utf-8")
    expect_path.write_text(expected_text, encoding="utf-8")

    show(note_id, uuid=uuid)

    ok, payload = _run_bridge(
        [
            "paste-into",
            "--html",
            str(html_path),
            "--expect-text",
            str(expect_path),
        ]
    )
    if not ok:
        raise PasteError(payload.get("error", "paste failed"))
    return payload


def where_the_paste_went(markers: list[str], scratch: Path) -> str:
    """After a paste the database never showed: whether it reached Notes'
    editor, told by the paste's own markers, which only it put there."""
    if not markers:
        return ""
    scratch.mkdir(parents=True, exist_ok=True)
    wanted = scratch / "paste-find.txt"
    wanted.write_text("\n".join(markers), encoding="utf-8")
    try:
        ok, payload = _run_bridge(["inspect-target", "--find", str(wanted)])
    except PasteError:
        return ""
    if not ok:
        return ""
    if payload.get("found"):
        return ": Notes' editor shows it, but Notes has not saved it"
    return ": the paste did not reach the note in Notes' editor"


def current_text(store: Store, pk: int) -> str:
    blob = store.body_blob(pk)
    return protobuf.note_text(blob) if blob else ""


def restored_snapshot_body(snapshot_dir: Path) -> tuple[str, list]:
    """A snapshot's body with its links put back, ready to paste.

    The snapshot body was read through the same lossy channel as everything
    else, so it carries no links at all. Pasting it as it stands is what
    `prepare_body` exists to prevent on the way in, and the way back needs it
    just as much.
    """
    body = (snapshot_dir / "body.html").read_text(encoding="utf-8")
    links, text = snapshot.load_links(snapshot_dir)
    result = reconstruct.restore_links(body, links, text)
    return reconstruct.keep_space_runs(result.body), result.missed


def rollback(note_id: str, snapshot_dir: Path, scratch: Path) -> list:
    """Undo a paste by pasting the snapshotted body back.

    Deliberately not `set body`: that would undo the edit and destroy the images
    at the same time, which is a worse outcome than the thing being undone.

    The links are restored first. Without that this "recovery" pasted a body
    with no anchors in it, so undoing a regression destroyed every hyperlink in
    the note, 80 of them on the reference note. The recovery path was lossier
    than the failure it recovered from.

    Returns the links that could not be located. Unlike the forward path this
    does **not** refuse when some are missed, because refusing would leave the
    note in the regressed state the rollback exists to escape. Restore what can
    be restored, and report the rest.
    """
    body, missed = restored_snapshot_body(snapshot_dir)
    # The note on screen now holds the *new* text, so the target check has to be
    # made against that, not against the snapshot.
    with Store() as store:
        meta = json.loads((snapshot_dir / "meta.json").read_text(encoding="utf-8"))
        on_disk = current_text(store, meta["pk"])
    paste_into(note_id, body, on_disk, scratch)
    return missed
