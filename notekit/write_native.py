"""Finishing a write through Notes' own model layer, beside a running Notes.app.

The helper, `notekit-native`, loads Apple's private NotesShared framework and
puts back what no body write carries, in one save: each tag the way Notes
itself makes one, an inline hashtag attachment and a U+FFFC carrying it
(measured identical, column for column, to a tag Notes.app typed), and each
image's View As size through the setter Notes.app uses (measured identical to
a size set in Notes.app, and uploaded). No keystroke, no clipboard, no
Accessibility, nothing on screen.

It is the default for an `edit` that has either to put back: a note that holds
tags, or whose working set adds them, since the alternative is a refusal,
and a paste edit of a note with View As sizes to
keep. `--finish ui` asks for the UI instead. Nothing else
runs the helper. If it cannot run, the command refuses and writes nothing; it
never falls back to the UI, and the UI never escalates to it.

**Beside Notes.app.** The helper writes with Notes.app
open, the way Notes' own extensions write, and never quits it. Notes sees the
change and uploads it on its own: a new tag's record within about 8 seconds,
the note within seconds to a few minutes. Nothing nudges it,
because the AppleScript move other tools use to make Notes upload marks a tag
only the moved note holds for deletion. When Notes.app is not running, it is
started hidden after the write so it uploads, and quit again once it has.
The sequence is: write, verify from the database through notekit's own decoder
straight away, then wait a while for the upload, and report "verified locally"
and "uploaded" as the separate facts they are. Once uploaded, a tag Notes
marked for deletion anyway is revived.

What it does not guarantee, because Notes uploads on its own schedule: that
the check comes before the upload. It runs straight after the helper's save,
which is seconds before the earliest upload measured, and the helper checks its
plan against the note before saving.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import helpers
from . import write_paste as wpaste
from .db import Store

HELPER = helpers.find("notekit-native")

#: macOS builds whose NotesShared has been checked against the manifest and run
#: through the store-copy tests.
VALIDATED_BUILDS = {"26A434", "26B131"}

#: The macOS versions native writes run on, by the number a build starts with:
#: 26 is macOS 27. Any release of one runs, validated or not, because two guards
#: stand in for the measurement: the helper refuses if any private method in its
#: manifest has changed or gone, and every write is checked against the database
#: afterwards and rolled back on a loss. Another version refuses until it has
#: been validated: see CONTRIBUTING.md, "A new macOS build".
SUPPORTED_MAJORS = {"26": "macOS 27"}

UPLOAD_TIMEOUT = 60.0

#: The helper's protocol. 2 replaced `insert-tags` with `finish`, which takes
#: tags and sizes in one save. 3 writes beside a running Notes.app. 4 adds
#: `apply`, native text edits.
PROTOCOL = 5

#: `preferredViewSize` as the helper takes it. Medium is not offered.
SIZE_CODES = {"large": 0, "small": 1}


class NativeError(RuntimeError):
    pass


def available() -> bool:
    return HELPER.exists()


def macos_build() -> str:
    return subprocess.run(
        ["sw_vers", "-buildVersion"], capture_output=True, text=True, timeout=10
    ).stdout.strip()


def build_status(build: str) -> str:
    """`validated` for a build measured itself, `supported` for another
    release of a supported macOS version, `unsupported` for anything else."""
    if build in VALIDATED_BUILDS:
        return "validated"
    match = re.match(r"(\d+)[A-Z]", build)
    if match and match.group(1) in SUPPORTED_MAJORS:
        return "supported"
    return "unsupported"


def supported_versions() -> str:
    return ", ".join(sorted(SUPPORTED_MAJORS.values()))


def run(command: str, request: dict | None = None, timeout: int = 120) -> dict:
    """Run one helper command. Every call is logged, without note text."""
    if not available():
        raise NativeError(
            helpers.missing("notekit-native")
        )
    proc = subprocess.run(
        [str(HELPER), command],
        input=json.dumps({"version": PROTOCOL, **(request or {})}),
        capture_output=True, text=True, timeout=timeout,
    )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        payload = {"ok": False, "error": f"unparseable helper output {proc.stdout[:160]!r}"}
    wpaste.log_bridge(["native", command], {k: v for k, v in payload.items()})
    return payload


def preflight() -> list[str]:
    """Every reason a native write cannot run here, empty when it can."""
    if not available():
        return [
            helpers.missing("notekit-native")
        ]
    problems = []
    build = macos_build()
    if build_status(build) == "unsupported":
        problems.append(
            f"macOS build {build} is not on a version notekit supports for native "
            f"writes ({supported_versions()})"
        )
    report = run("preflight")
    if not report.get("ok"):
        problems.append(f"the helper's preflight failed: {report.get('error')}")
    return problems


def notes_running() -> bool:
    return bool(run("notes-state").get("running"))


def quit_notes() -> bool:
    """Quit Notes.app and wait. Returns whether it was running."""
    result = run("quit-notes", timeout=60)
    if not result.get("ok"):
        raise NativeError(result.get("error", "Notes.app did not quit"))
    return bool(result.get("was_running"))


def launch_notes() -> None:
    run("launch-notes")


@dataclass
class Finished:
    names: list[str]
    sha256: str
    needs_push: bool
    #: (attachment identifier, size) for each size set.
    sized: list[tuple[str, str]] = field(default_factory=list)
    #: The UUID of the note each new note-link chip points at.
    linked: list[str] = field(default_factory=list)


def finish(
    note_uuid: str,
    replica: str,
    expect_sha256: str,
    tags: list[tuple[str, str]],
    sizes: list[tuple[str, str]] = (),
    store_dir: Path | None = None,
    links: list[tuple[str, str]] = (),
) -> Finished:
    """Put the tags, note-links and sizes in, in one save.

    `tags` is [(name, target)], each target replaced by its tag; `links` is
    [(note UUID, target)], each target replaced by a note-link chip to that
    note, made the way Notes makes one; `sizes` is [(attachment identifier,
    "small" or "large")]. Written beside Notes.app if it runs, which uploads
    the change on its own, so the caller checks it at once.
    """
    unknown = [size for _, size in sizes if size not in SIZE_CODES]
    if unknown:
        raise NativeError(f"View As {unknown[0]} cannot be set: only "
                          f"{' and '.join(SIZE_CODES)}")
    request = {
        "note": note_uuid.upper(),
        "replica": replica,
        "expect_sha256": expect_sha256,
        "tags": [{"name": name, "target": target} for name, target in tags],
        "links": [{"note": note.upper(), "target": target} for note, target in links],
        "sizes": [{"attachment": ident, "size": SIZE_CODES[size]} for ident, size in sizes],
    }
    if store_dir is not None:
        request["store_dir"] = str(store_dir)
    result = run("finish", request)
    if not result.get("ok"):
        raise NativeError(result.get("error", "the native write failed"))
    names = {code: name for name, code in SIZE_CODES.items()}
    return Finished(
        names=[t["name"] for t in result.get("tags", [])],
        sha256=result.get("sha256", ""),
        needs_push=bool(result.get("needs_push")),
        sized=[(s["identifier"], names.get(s["size"], str(s["size"])))
               for s in result.get("sizes", [])],
        linked=[link["note"] for link in result.get("links", [])],
    )


def revive_tags(
    note_uuid: str,
    replica: str,
    names: list[str],
    store_dir: Path | None = None,
) -> dict:
    """Take the deletion mark off each named tag the note holds.

    An AppleScript move of a note marks a tag only that note holds for
    deletion, and the record is purged once the mark uploads.
    The helper refuses a name the note does not hold as a live inline tag, and
    anything that would change more than those tags. Returns {"revived",
    "already", "changed"}.
    """
    request = {"note": note_uuid.upper(), "replica": replica, "tags": list(names)}
    if store_dir is not None:
        request["store_dir"] = str(store_dir)
    result = run("revive-tags", request)
    if not result.get("ok"):
        raise NativeError(result.get("error", "reviving the tags failed"))
    return result


def apply(
    note_uuid: str,
    replica: str,
    sha256: str,
    result_sha256: str,
    ops: list[dict],
    store_dir: Path | None = None,
) -> dict:
    """Text edits through Notes' own edit recipe, in one save (protocol 4).

    `ops` are `{"op": "replace", "at", "length", "old", "runs": [{"text",
    "link"?, "style"?}]}` and `{"op": "link", "at", "length", "url"}`, at UTF-16
    offsets into the text whose SHA-256 is `sha256`. The helper refuses an
    operation over an attachment character, and saves only if the result's
    SHA-256 is `result_sha256`.
    """
    request = {
        "note": note_uuid.upper(),
        "replica": replica,
        "expect_sha256": sha256,
        "result_sha256": result_sha256,
        "ops": ops,
    }
    if store_dir is not None:
        request["store_dir"] = str(store_dir)
    result = run("apply", request)
    if not result.get("ok"):
        raise NativeError(result.get("error", "the native edit failed"))
    return result


def needs_push(pk: int) -> bool | None:
    """Whether the note has local changes iCloud has not got, from the database.

    Notes keeps it as a version pair in the note's cloud state: the local version
    moves on every change, and the synced version catches up on upload. Measured
    on a copy after a native write: 23 against 22, and equal on untouched notes.
    """
    with Store() as store:
        row = store.conn.execute(
            """
            SELECT c.ZCURRENTLOCALVERSION AS local, c.ZLATESTVERSIONSYNCEDTOCLOUD AS synced
              FROM ZICCLOUDSYNCINGOBJECT n
              JOIN ZICCLOUDSTATE c ON c.Z_PK = n.ZCLOUDSTATE
             WHERE n.Z_PK = ?
            """,
            (pk,),
        ).fetchone()
    if row is None or row["local"] is None:
        return None
    return (row["local"] or 0) > (row["synced"] or 0)


def sizes_pending(identifiers: list[str]) -> list[str]:
    """The attachments whose size iCloud has not got yet.

    A size travels in the attachment's user-specific record, so it is uploaded
    when ZNEEDSTOSAVEUSERSPECIFICRECORD clears, not when a version catches up
    (measured live: about 6 seconds).
    """
    if not identifiers:
        return []
    marks = ",".join("?" * len(identifiers))
    with Store() as store:
        rows = store.conn.execute(
            f"SELECT ZIDENTIFIER, ZNEEDSTOSAVEUSERSPECIFICRECORD FROM ZICCLOUDSYNCINGOBJECT"
            f" WHERE UPPER(ZIDENTIFIER) IN ({marks})",
            [i.upper() for i in identifiers],
        ).fetchall()
    return [r[0] for r in rows if r[1]]


def marked_tags(names: list[str]) -> list[str]:
    """Those of `names` whose tag record is marked for deletion.

    The note keeps its inline tag, so its text looks right, but a marked
    record drops out of the Tags list and is purged once the mark uploads.
    A name with no record at all is not reported here: the
    oracle's tag check already covers a tag the note lost.
    """
    if not names:
        return []
    with Store() as store:
        rows = store.conn.execute(
            """
            SELECT h.ZDISPLAYTEXT, h.ZMARKEDFORDELETION FROM ZICCLOUDSYNCINGOBJECT h
              JOIN Z_PRIMARYKEY e ON e.Z_ENT = h.Z_ENT AND e.Z_NAME = 'ICHashtag'
            """
        ).fetchall()
    marked = {(r[0] or "").lstrip("#").casefold() for r in rows if r[1]}
    live = {(r[0] or "").lstrip("#").casefold() for r in rows if not r[1]}
    return [n for n in names if n.lstrip("#").casefold() in marked - live]


def wait_for_upload(pk: int, sized: list[str] = (), timeout: float = UPLOAD_TIMEOUT) -> bool:
    """Until the note and every sized attachment are uploaded, or the timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if needs_push(pk) is False and not sizes_pending(list(sized)):
            return True
        time.sleep(2.0)
    return False


def create(folder: str, runs: list[dict], result_sha256: str, replica: str,
           store_dir: Path | None = None) -> dict:
    """A new note in a folder, made by Notes' own factory (protocol 5).

    `runs` are `{"text", "link"?, "style"}` with style title, body, todo or
    todo-done. The helper saves only if the note's text has SHA-256
    `result_sha256`, written as `replica`, and returns its identifier.
    """
    request = {"folder": folder, "runs": runs, "result_sha256": result_sha256,
               "replica": replica}
    if store_dir is not None:
        request["store_dir"] = str(store_dir)
    result = run("create", request)
    if not result.get("ok"):
        raise NativeError(result.get("error", "the native create failed"))
    return result


def folder_identity(store: Store, pk: int) -> tuple[str | None, str | None]:
    """A folder's identifier and its account's, which the replica is bound to."""
    account = store.account_column("ICFolder", "ZACCOUNT3")
    row = store.conn.execute(
        f"""
        SELECT f.ZIDENTIFIER, a.ZIDENTIFIER FROM ZICCLOUDSYNCINGOBJECT f
          LEFT JOIN ZICCLOUDSYNCINGOBJECT a ON a.Z_PK = f.{account}
         WHERE f.Z_PK = ?
        """,
        (pk,),
    ).fetchone()
    return (row[0], row[1]) if row else (None, None)


def account_of(store: Store, pk: int) -> str | None:
    """The identifier of the account a note belongs to, which the replica ID is bound to."""
    account = store.account_column("ICNote", "ZACCOUNT7")
    row = store.conn.execute(
        f"""
        SELECT a.ZIDENTIFIER FROM ZICCLOUDSYNCINGOBJECT n
          JOIN ZICCLOUDSYNCINGOBJECT a ON a.Z_PK = n.{account}
         WHERE n.Z_PK = ?
        """,
        (pk,),
    ).fetchone()
    return row[0] if row else None
