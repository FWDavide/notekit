"""Take a restorable snapshot of a note before writing to it.

Every write is preceded by one of these. The snapshot holds the body HTML as the
app returns it, the note text as the database stores it, and the oracle
measurement, so a regression can be both detected and undone.

The body HTML alone is not a sufficient backup, which is the whole lesson of this
project: it does not carry links and it does not carry internal note-links. The
note text and the oracle are what make the snapshot honest about what a restore
can and cannot bring back.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import chips, ids, osa, protobuf, sizes, tags
from .db import Store
from .oracle import Oracle, measure

SNAPSHOT_ROOT = Path.home() / ".notekit" / "snapshots"


class SnapshotError(RuntimeError):
    pass


def take(store: Store, pk: int, label: str = "edit") -> Path:
    """Capture a note. Returns the snapshot directory."""
    note = store.note_by_pk(pk)
    if note is None:
        raise SnapshotError(f"no note with primary key {pk}")

    note_id = ids.applescript_id(ids.store_uuid(store), pk)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = SNAPSHOT_ROOT / f"{stamp}-p{pk}-{label}"
    out.mkdir(parents=True, exist_ok=True)

    osa.dump_body(note_id, out / "body.html")

    # A zero-length read is ambiguous: either a genuinely empty note or a failed
    # read. Confusing the two is what blanked eight vault notes.
    if (out / "body.html").stat().st_size == 0 and not osa.is_genuinely_empty(
        note_id
    ):
        raise SnapshotError(
            "the note read back empty but is not empty in the app. Refusing to "
            "snapshot, and therefore refusing to write."
        )

    blob = store.body_blob(pk)
    if blob:
        (out / "note-text.txt").write_text(
            protobuf.note_text(blob), encoding="utf-8"
        )
        (out / "links.json").write_text(
            json.dumps([asdict(link) for link in protobuf.links(blob)], indent=2),
            encoding="utf-8",
        )
        # What a rollback needs to put the tags back: the body above holds a
        # bare <br> where each one was, and these say which <br> and what name.
        # Without them a rollback could only restore the line breaks, which is
        # how a tag a paste edit lost was lost a second time by its rollback.
        (out / "runs.json").write_text(
            json.dumps(
                [asdict(run) for run in protobuf.attachment_runs(blob)], indent=2
            ),
            encoding="utf-8",
        )
    text, runs, urls, found = tags.context(store, note)
    (out / "tags.json").write_text(
        json.dumps(
            {"tags": [asdict(t) for t in found], "urls": urls,
             "chips": [asdict(c) for c in chips.located(store, note)]},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # What a rollback through paste cannot carry: each image's and link
    # preview's View As size, by position, so it can be reported and, once
    # notekit can set sizes, put back.
    (out / "sizes.json").write_text(
        json.dumps([asdict(s) for s in sizes.located(note, blob)], indent=2),
        encoding="utf-8",
    )

    measured = measure(store, note)
    (out / "oracle.json").write_text(measured.to_json(), encoding="utf-8")
    (out / "meta.json").write_text(
        json.dumps(
            {"id": note_id, "pk": pk, "title": note.title, "taken": stamp},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return out


def load_links(snapshot: Path) -> tuple[list[protobuf.Link], str]:
    """The links and note text captured beside a snapshot's body.

    `take` writes both for one reason: the body HTML it sits next to carries no
    links, so anything that pastes that body back has to put them in again
    first. Returns empty when the note had no body blob, which is also the case
    where it had no links.
    """
    links_path = snapshot / "links.json"
    text_path = snapshot / "note-text.txt"
    if not links_path.exists() or not text_path.exists():
        return [], ""
    rows = json.loads(links_path.read_text(encoding="utf-8"))
    return (
        [protobuf.Link(**row) for row in rows],
        text_path.read_text(encoding="utf-8"),
    )


def load_chips(snapshot: Path) -> list[chips.Chip]:
    """The note-link chips a snapshot recorded, for a rollback to put back.

    A snapshot taken before chips were recorded returns none, which is honest:
    it cannot say where they were.
    """
    path = snapshot / "tags.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [chips.Chip(**row) for row in data.get("chips", [])]


def load_tags(
    snapshot: Path,
) -> tuple[str, list[protobuf.AttachmentRun], dict[str, str], list[tags.Tag]]:
    """The note text, attachment runs, preview URLs and tags a snapshot recorded.

    Exactly what `tags.place` takes, so a rollback can find each tag's `<br>` in
    the snapshot body the same way `read` does. A snapshot taken before tags were
    recorded returns no tags, which is honest: it has nothing to put back.
    """
    text_path = snapshot / "note-text.txt"
    runs_path = snapshot / "runs.json"
    tags_path = snapshot / "tags.json"
    text = text_path.read_text(encoding="utf-8") if text_path.exists() else ""
    runs = (
        [
            protobuf.AttachmentRun(**row)
            for row in json.loads(runs_path.read_text(encoding="utf-8"))
        ]
        if runs_path.exists()
        else []
    )
    if not tags_path.exists():
        return text, runs, {}, []
    data = json.loads(tags_path.read_text(encoding="utf-8"))
    return (
        text,
        runs,
        data.get("urls", {}),
        [tags.Tag(**row) for row in data.get("tags", [])],
    )


def load_oracle(snapshot: Path) -> Oracle:
    data = json.loads((snapshot / "oracle.json").read_text(encoding="utf-8"))
    return Oracle(**data)


def restore(snapshot: Path) -> None:
    """Put the snapshotted body back.

    Honest about its limits: this restores the body, so it recovers text and
    structure. It cannot recover internal note-links, because they were never in
    the body to begin with, and it will not recover hyperlinks unless the caller
    reconstructs them first.
    """
    meta = json.loads((snapshot / "meta.json").read_text(encoding="utf-8"))
    body = snapshot / "body.html"
    if not body.exists():
        raise SnapshotError(f"snapshot {snapshot} has no body.html")
    osa.run(SET_BODY, [meta["id"], str(body)])


SET_BODY = """
on run argv
    set noteId to item 1 of argv
    set bodyPath to item 2 of argv
    set b to (read (POSIX file bodyPath) as «class utf8»)
    tell application "Notes"
        set body of note id noteId to b
    end tell
    return "ok"
end run
"""


def attachment_ids(pk: int) -> tuple[str, ...]:
    """The note's attachments in text order, by identifier."""
    with Store() as store:
        blob = store.body_blob(pk)
    return _ids(blob)


def _ids(blob: bytes | None) -> tuple[str, ...]:
    return tuple(r.identifier for r in protobuf.attachment_runs(blob)) if blob else ()


def wait_for_settle(
    pk: int, before: Oracle, timeout: float = 20.0, attachments: tuple[str, ...] | None = None
) -> tuple[Oracle, bool]:
    """Poll the database until it reflects the write.

    Returns the measurement and whether a change was actually observed.

    The lag is usually a second or two, but it is not bounded. Notes holds
    changes in its own context and defers the write: a trash of three notes was
    still absent from the database more than two minutes later, with AppleScript
    already reporting them in Recently Deleted and a 110 MB uncheckpointed WAL.

    That matters for honesty rather than for safety. An unsettled read equals the
    before state, so it produces no false regression and no false rollback. What
    it does produce is a false claim of verification, which is why the caller is
    told whether the change was seen rather than being left to assume it.

    A paste that leaves the text as it was, such as one that only asks for a
    View As size, changes neither the text nor the number of attachments, so
    those alone never see it land. A paste makes every attachment anew, though,
    so `attachments`, the note's identifiers taken before the paste, counts a
    change of identifiers as the write landing.
    """
    deadline = time.time() + timeout
    last = before
    while time.time() < deadline:
        time.sleep(0.75)
        with Store() as store:
            note = store.note_by_pk(pk)
            if note is None:
                continue
            last = measure(store, note)
            renewed = attachments is not None and _ids(store.body_blob(pk)) != attachments
        if last.text_sha256 != before.text_sha256 or last.anchors != before.anchors or renewed:
            return last, True
    return last, False
