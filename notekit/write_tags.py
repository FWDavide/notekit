"""Type a note's tags back in after a body write, and roll back the same way.

No write carries a tag: a body read returns it as a bare `<br>`, and a pasted or
written `#name` is plain text. So a tagged note is written in two halves. First
the body goes in with a unique marker where each tag belongs. Then each marker
is selected and the tag typed over it, which is the only thing that creates one.

What was measured, and what each choice below rests on:

  * **The terminator decides the text.** Space ends a tag and leaves the space.
    Tab leaves a tab. Escape, the right arrow and no terminator at all leave
    plain `#name` text and no tag. So the character after the marker is
    selected with it and typed again as the terminator: a space is replaced by
    space, a newline by Return. Anywhere else, at the end of the note or before
    a parenthesis, which does not end a tag, the tag is ended with space and the
    space taken back with Backspace, which keeps the tag. All three were exact.
  * **Names are typed as Unicode key events.** System Events typed `#nkcafé` as
    `#nkcafa`, because it maps characters onto the keyboard layout. Unicode
    events typed accents and CJK exactly.
  * **The caret is placed on a marker, not at an offset.** The editor's offsets
    equalled the database's on every step measured, so an offset would have
    worked there, but it proves only a position. A marker proves the note and the
    place at once, because the selection reads back as text nobody else has.

Every keystroke goes through the bridge's `type-at`, which refuses unless the
marker is on screen exactly once, focus is on that editor, and the selection is
exactly the marker. A failure before the first key is retried after reopening the
note. A failure after it is not retried, and the write is rolled back.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import time
from dataclasses import dataclass, field

from . import protobuf, reconstruct, snapshot, tags
from . import write_paste as wpaste
from .db import Store
from .oracle import Oracle, measure

OPEN_TIMEOUT = 10.0
RETRIES = 3


class TagWriteError(RuntimeError):
    """Typing could not be completed. Says whether any key was sent."""

    def __init__(self, message: str, keys_sent: bool):
        super().__init__(message)
        self.keys_sent = keys_sent


def _bridge(*args: str) -> dict:
    if not wpaste.bridge_available():
        raise TagWriteError(wpaste.helpers.missing("notekit-bridge"), False)
    proc = subprocess.run(
        [str(wpaste.BRIDGE), *args], capture_output=True, text=True, timeout=120
    )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        payload = {"ok": False, "error": f"unparseable bridge output {proc.stdout[:160]!r}"}
    wpaste.log_bridge(args, payload)
    return payload


def frontmost_app() -> str | None:
    """The bundle id of the app in front, so the screen can be handed back."""
    try:
        out = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to get bundle identifier of '
             "first process whose frontmost is true"],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        return None
    return out.stdout.strip() or None


@contextlib.contextmanager
def screen_handed_back():
    """Return the front to whatever app had it before notes were typed into.

    A run that ends with Notes in front and a note's editor focused leaves the
    next keystroke, from anyone, going into that note. Twice a real note was
    changed in the seconds before a live run, at the moment the user was
    answering in the terminal, with Notes left in front by the run before.
    """
    previous = frontmost_app()
    try:
        yield
    finally:
        if previous and previous != "com.apple.Notes":
            subprocess.run(
                ["osascript", "-e", f'tell application id "{previous}" to activate'],
                capture_output=True, text=True, timeout=10,
            )


def open_note(uuid: str, probe: str, timeout: float = OPEN_TIMEOUT) -> str:
    """Put the note on screen with `open applenotes:note/<uuid>` and wait for it.

    The URL moves the app's own selection, which `show note id` does not.
    Waits until the editor holds `probe` on two reads in a row,
    because right after a paste the window was seen to vanish between one read
    and the next, and returns the editor's text.
    """
    last = "nothing read"
    subprocess.run(["open", f"applenotes:note/{uuid}"], check=False)
    wpaste.log_bridge(["open", f"applenotes:note/{uuid}"], {"ok": True})
    deadline = time.time() + timeout
    seen = 0
    while time.time() < deadline:
        time.sleep(0.5)
        state = _bridge("editor-state", "--holding", probe) if probe else _bridge(
            "editor-state"
        )
        if state.get("ok") and probe in state.get("text", ""):
            seen += 1
            if seen >= 2:
                return state["text"]
        else:
            seen = 0
            last = state.get("error") or "the note on screen does not hold the marker"
    raise TagWriteError(f"could not get the note on screen: {last}", False)


def preflight(uuid: str, text: str) -> None:
    """Prove the note can be put on screen before anything is written to it.

    Typing comes after the body write, so a missing Accessibility grant or a
    window that will not open would otherwise be found only once the body holds
    markers where its tags belong. Opening the note first, and seeing its first
    line in the editor, settles that while nothing has been written.
    """
    probe = next((line.strip() for line in text.split("\n") if line.strip()), "")
    open_note(uuid, probe[:40])


def strategy(
    text: str, marker: str, no_final_newline: bool = False
) -> tuple[str, str, str]:
    """(selection, terminator, keys after) for one marker, from what follows it.

    `no_final_newline` says the note had no newline at the end before the
    write. A body write ends the note with one regardless, so when this marker
    is followed by nothing but that newline, it is selected with the marker and
    not typed back, which leaves the tag last, as it was.
    """
    at = text.find(marker)
    end = at + len(marker)
    following = text[end : end + 1] if at >= 0 else ""
    if following == "\n" and no_final_newline and end + 1 == len(text):
        return marker + "\n", "space", "backspace"
    if following == " ":
        return marker + " ", "space", ""
    if following == "\n":
        return marker + "\n", "return", ""
    return marker, "space", "backspace"


def expected_text(
    text: str, marks: list[tuple[str, str]], no_final_newline: bool = False
) -> str:
    """The note text once every marker has become its tag."""
    for marker, _ in marks:
        if no_final_newline and text.endswith(marker + "\n"):
            text = text[: -1]
        text = text.replace(marker, protobuf.OBJECT_REPLACEMENT)
    return text


def type_tags(
    uuid: str, marks: list[tuple[str, str]], no_final_newline: bool = False
) -> str:
    """Type every tag over its marker. Returns the editor text before typing."""
    if not marks:
        return ""
    text = open_note(uuid, marks[0][0])
    for marker, _ in marks:
        count = text.count(marker)
        if count != 1:
            raise TagWriteError(
                f"marker {marker} is in the note {count} time(s) after the write, "
                f"not once, so its tag has nowhere provable to go",
                False,
            )
    before = text
    for marker, name in marks:
        select, terminator, after = strategy(text, marker, no_final_newline)
        errors: list[str] = []
        for attempt in range(RETRIES):
            payload = _bridge(
                "type-at", "--select", select, "--text", name,
                "--terminator", terminator, "--after", after, "--method", "unicode",
            )
            if payload.get("ok"):
                break
            errors.append(str(payload.get("error")))
            if payload.get("keystrokes_sent"):
                raise TagWriteError(
                    f"typing {name} failed part way: {payload.get('error')}", True
                )
            if attempt == RETRIES - 1:
                raise TagWriteError(
                    f"could not type {name}: {' / '.join(errors)}", False
                )
            open_note(uuid, marker)
        if payload.get("target_still_present"):
            raise TagWriteError(f"the marker for {name} is still on screen", True)
    return before


@dataclass
class Outcome:
    """What a tagged write did, as measured from the database afterwards."""

    settled: bool
    after: Oracle | None = None
    problems: list[str] = field(default_factory=list)


def verify(
    pk: int,
    before: Oracle,
    written: Oracle,
    expected: str | None,
    intended: list[str],
    intended_links: list[str] | None = None,
) -> Outcome:
    """Wait for the database, then check text, tag names and every other field.

    `written` is the measurement after the body write and before typing, so the
    settle waits for the typing itself to land. With nothing typed, because
    every tag was removed on purpose, there is no typing to wait for and no
    expected text to hold it to, and the write is checked as it stands.
    """
    if expected is None:
        after, settled = written, True
    else:
        after, settled = snapshot.wait_for_settle(pk, written, timeout=30)
    if not settled:
        return Outcome(settled=False, after=after)
    with Store() as store:
        blob = store.body_blob(pk)
        text = protobuf.note_text(blob) if blob else ""
    problems = []
    if expected is not None and text != expected:
        a, b = _diff(expected, text)
        problems.append(f"the text is not as intended: expected {a!r}, found {b!r}")
    problems += before.regressions(
        after, intended_hashtags=intended, intended_links=intended_links
    )
    extra = tags.missing(after.hashtags, intended)
    if extra:
        problems.append(f"unexpected tags: {extra}")
    return Outcome(settled=True, after=after, problems=problems)


def _diff(a: str, b: str) -> tuple[str, str]:
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    j = 0
    while j < min(len(a), len(b)) - i and a[-1 - j] == b[-1 - j]:
        j += 1
    show = lambda s: s.replace(protobuf.OBJECT_REPLACEMENT, "[tag]")[:80]  # noqa: E731
    return show(a[i : len(a) - j]), show(b[i : len(b) - j])


def measure_pk(pk: int) -> Oracle:
    with Store() as store:
        return measure(store, store.note_by_pk(pk))


def current_text(pk: int) -> str:
    with Store() as store:
        return wpaste.current_text(store, pk)


# ---- rollback ---------------------------------------------------------


@dataclass
class RollbackBody:
    """A snapshot body made ready to write back, links and tag markers in."""

    marked: tags.Marked
    links_missed: list
    tags_unplaced: list[str]
    snapshot_text: str
    snapshot_tags: list[str]
    #: The notes the snapshot's chips open, and how many could not be placed.
    snapshot_links: list[str] = field(default_factory=list)
    chips_unplaced: int = 0


def rollback_body(snapshot_dir) -> RollbackBody:
    """The snapshot body with its links and its tags put back in.

    The body was read through the lossy channel, so it holds no links and a bare
    `<br>` where each tag was. Links are restored from links.json as section 13
    requires, and each tag's `<br>` is found the same way `read` finds it, from
    the text and runs the snapshot recorded beside it.

    Never refuses. A tag that cannot be placed is returned by name, so the caller
    can say so, rather than stranding the note in the state being undone.
    """
    raw = (snapshot_dir / "body.html").read_text(encoding="utf-8")
    text, runs, urls, found = snapshot.load_tags(snapshot_dir)
    found_chips = snapshot.load_chips(snapshot_dir)
    placed = tags.place(raw, text, runs, urls, found, found_chips)
    links, link_text = snapshot.load_links(snapshot_dir)
    restored = reconstruct.restore_links(placed.body, links, link_text)
    anchored = [t for t in found if t.anchored]
    linked = [c for c in found_chips if c.anchored]
    marked = tags.mark(restored.body)
    marked.body = reconstruct.keep_space_runs(marked.body)
    return RollbackBody(
        marked=marked,
        links_missed=restored.missed,
        tags_unplaced=[t.name for t in anchored if t.identifier not in placed.placed],
        snapshot_text=text,
        snapshot_tags=[t.name for t in anchored],
        snapshot_links=[c.target for c in linked if c.identifier in placed.placed],
        chips_unplaced=sum(1 for c in linked if c.identifier not in placed.placed),
    )


def write_headless(note_id: str, body: str, scratch) -> None:
    from . import write_headless as whl

    whl.apply_write(note_id, body, scratch)


def rollback(
    note_id: str,
    uuid: str,
    pk: int,
    snapshot_dir,
    path: str,
    scratch,
    writer=None,
) -> list[str]:
    """Put the snapshot back, tags included, and say what is still not right.

    Goes back through the path the write took: a `set body` for a note the
    headless path wrote, a paste for one the paste path wrote, because a set body
    would destroy the images a paste preserved. Returns the problems left after
    the rollback has been verified, empty when the note matches the snapshot.
    """
    from . import sizes as sizemod

    writer = writer or TypedTags()
    prepared = rollback_body(snapshot_dir)
    # Only the native writer can put sizes back; through the UI they stay as
    # the paste leaves them, and the rollback says so below.
    want = sizemod.from_snapshot(snapshot_dir)
    problems: list[str] = []
    before = measure_pk(pk)
    renewed = snapshot.attachment_ids(pk) if path == "paste" else None
    if path == "paste":
        wpaste.paste_into(
            note_id, prepared.marked.body, current_text(pk), scratch, uuid=uuid
        )
    else:
        write_headless(note_id, prepared.marked.body, scratch / "rollback.html")
    written, settled = snapshot.wait_for_settle(pk, before, timeout=30, attachments=renewed)
    if not settled:
        markers = [m for m, _ in prepared.marked.marks + prepared.marked.links]
        problems.append("the database did not show the restored body"
                        + wpaste.where_the_paste_went(markers, scratch))
    no_final_newline = bool(prepared.snapshot_text) and not prepared.snapshot_text.endswith("\n")
    objects = prepared.marked.marks + prepared.marked.links
    try:
        typed_over = writer.put(uuid, pk, prepared.marked.marks, no_final_newline,
                                want if writer.name == "native" else None,
                                links=prepared.marked.links)
    except TagWriteError as exc:
        left = ", ".join(f"{m} where {n} belongs" for m, n in objects)
        problems.append(f"tags, links or sizes not put back: {exc}. The note may hold {left}")
        typed_over = ""
    if objects and typed_over:
        outcome = verify(
            pk,
            snapshot.load_oracle(snapshot_dir),
            written,
            expected_text(typed_over, objects, no_final_newline),
            prepared.snapshot_tags,
            prepared.snapshot_links,
        )
        if not outcome.settled:
            problems.append("the tags have not reached the database yet")
        problems += outcome.problems
        problems += writer.check(pk)
    if want is not None:
        problems += writer.size_report(pk, want)
    if prepared.tags_unplaced:
        problems.append(
            f"tags that could not be placed in the snapshot body: "
            f"{tags.phrase(prepared.tags_unplaced)}"
        )
    if prepared.chips_unplaced:
        problems.append(
            f"{prepared.chips_unplaced} note-link chip(s) could not be placed in the "
            f"snapshot body"
        )
    if prepared.links_missed:
        problems.append(
            f"{len(prepared.links_missed)} link(s) could not be located in the "
            f"snapshot body"
        )
    with Store() as store:
        final_text = wpaste.current_text(store, pk)
    if final_text != prepared.snapshot_text:
        a, b = _diff(prepared.snapshot_text, final_text)
        problems.append(
            f"the restored text differs from the snapshot: expected {a!r}, found {b!r}"
        )
    if not problems and objects:
        writer.committed(pk)
    return problems


# ---- how the write is finished --------------------------------------------
#
# Both writers take a note whose body already holds a marker where each tag
# belongs, and put the tags there; the native one also puts back each View As
# size the working set asks for. Everything around them,
# the snapshot, the body write, the verification and the rollback, is shared,
# so neither can skip a check the other makes.


class TypedTags:
    """Select each marker through the bridge and type the tag over it."""

    name = "typed"
    sized: list[str] = []

    def session(self):
        return screen_handed_back()

    def preflight(self, uuid: str, text: str) -> None:
        preflight(uuid, text)

    def put(self, uuid: str, pk: int, marks, no_final_newline: bool, want=None,
            links=()) -> str:
        if want is not None:
            raise TagWriteError("View As sizes cannot be set through the UI yet", False)
        if links:
            raise TagWriteError("note-link chips can only be put back natively", False)
        return type_tags(uuid, marks, no_final_newline)

    def check(self, pk: int) -> list[str]:
        return []

    def size_report(self, pk: int, want) -> list[str]:
        return []

    def committed(self, pk: int) -> None:
        pass

    def finish(self, pk: int) -> list[str]:
        return []


class NativeFinish:
    """Finish the write through Notes' own model layer, beside Notes.app.

    No keystroke, no clipboard and no Accessibility: the helper replaces each
    marker with a tag made the way Notes makes one, and sets each View As size
    the paste lost, in one save (`write_native`), with Notes.app left open.
    It holds the replica lock for the whole write, so its
    replica ID is checked against the note before the write and recorded only
    after the write is verified.
    """

    name = "native"

    def __init__(self, replicas=None):
        from . import replica

        self.replicas = replicas or replica.Replicas()
        self.was_running: bool | None = None
        self.account: str | None = None
        self.note: str | None = None
        self.rotated: str | None = None
        #: Whether the helper saved, so `finish` has an upload to wait for.
        self.wrote = False
        #: The attachments it sized, for the upload check.
        self.sized: list[str] = []
        #: Sizes it could not even try, such as an image count that changed.
        self.size_problems: list[str] = []

    @contextlib.contextmanager
    def session(self):
        from . import write_native

        with self.replicas.locked():
            self.was_running = write_native.notes_running()
            yield self

    def preflight(self, uuid: str, text: str) -> None:
        from . import write_native

        problems = write_native.preflight()
        if problems:
            raise TagWriteError("; ".join(problems), False)

    def put(self, uuid: str, pk: int, marks, no_final_newline: bool, want=None,
            links=()) -> str:
        import hashlib

        from . import sizes as sizemod
        from . import write_native

        with Store() as store:
            follows = store.note_by_pk(pk).attachment_view
        if not marks and not links and not (want is not None and want.needed(follows)):
            return ""
        with Store() as store:
            blob = store.body_blob(pk)
            text = protobuf.note_text(blob) if blob else ""
            self.account = write_native.account_of(store, pk)
            note = store.note_by_pk(pk)
            after = sizemod.located(note, blob)
        size_targets: list[tuple[str, str]] = []
        if want is not None:
            size_targets, self.size_problems = sizemod.targets(after, want, note.attachment_view)
        if not marks and not links and not size_targets:
            return text
        for marker, name in [*marks, *links]:
            if text.count(marker) != 1:
                raise TagWriteError(
                    f"marker {marker} for {name} is in the note {text.count(marker)} "
                    f"time(s) after the write, not once",
                    False,
                )
        if not self.account:
            raise TagWriteError("the note's account could not be found", False)

        def target(marker: str) -> str:
            last = no_final_newline and text.endswith(marker + "\n")
            return marker + "\n" if last else marker

        targets = [(name, target(marker)) for marker, name in marks]
        link_targets = [(opens, target(marker)) for marker, opens in links]
        self.note = uuid
        replica_id, self.rotated = self.replicas.for_note(self.account, uuid, blob)
        try:
            result = write_native.finish(
                uuid,
                replica_id,
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
                targets,
                size_targets,
                links=link_targets,
            )
        except write_native.NativeError as exc:
            raise TagWriteError(f"the native write refused, and saved nothing: {exc}", False)
        self.wrote = True
        self.sized += [ident for ident, _ in result.sized]
        return text

    def check(self, pk: int) -> list[str]:
        with Store() as store:
            blob = store.body_blob(pk)
        return [
            f"replica invariant broken: {p}"
            for p in (protobuf.replica_violations(blob) if blob else [])
        ]

    def size_report(self, pk: int, want) -> list[str]:
        """Every size not as asked, from the database. Reported, never rolled back."""
        from . import sizes as sizemod

        with Store() as store:
            after = sizemod.located(store.note_by_pk(pk), store.body_blob(pk))
        return self.size_problems + sizemod.check(after, want)

    def committed(self, pk: int) -> None:
        if not (self.account and self.note):
            return
        with Store() as store:
            blob = store.body_blob(pk)
        if blob:
            self.replicas.record(self.account, self.note, blob)

    def finish(self, pk: int) -> list[str]:
        """Wait for Notes to upload, and say whether it did.

        Notes uploads a write made beside it on its own: nothing here nudges
        it. If it was not running, it is started hidden so it can, and quit
        again once it has. Once uploaded, a tag of the note that Notes marked
        for deletion anyway is revived, so it stays in the Tags list.
        """
        from . import write_native

        if not self.wrote:
            return []
        out = []
        if self.rotated:
            out.append(f"replica rotated: {self.rotated}")
        launched = False
        if not write_native.notes_running():
            write_native.launch_notes()
            launched = True
        if not write_native.wait_for_upload(pk, self.sized):
            out.append(
                "verified locally, upload pending: Notes.app uploads it on its own, "
                "which can take a few minutes. `notekit inspect` shows when it has."
            )
            return out
        out.append("uploaded: iCloud has the change")
        out += self.revive_marked(pk)
        if launched and self.was_running is False:
            try:
                write_native.quit_notes()
            except write_native.NativeError:
                pass
        return out

    def revive_marked(self, pk: int) -> list[str]:
        """Take Notes' deletion mark off a tag the note still holds."""
        from . import write_native

        with Store() as store:
            names = measure(store, store.note_by_pk(pk)).hashtags
        marked = write_native.marked_tags(names)
        if not marked or not (self.account and self.note):
            return []
        replica_id, _ = self.replicas.for_note(self.account, self.note, None)
        try:
            result = write_native.revive_tags(self.note, replica_id, marked)
        except write_native.NativeError as exc:
            return [f"WARNING: Notes marked {tags.phrase(marked)} for deletion, and "
                    f"reviving failed: {exc}. Delete the tag in the note and press Undo."]
        return [f"Notes marked {tags.phrase(result.get('revived', []))} for deletion "
                f"after the upload; revived"]


#: How long `move` watches for Notes' mark. Notes marked the tag within a
#: second in every run (QNDK 0.3 s, the nudge 0.9 s, WRJP within 30 s).
MOVE_MARK_WAIT = 15.0


def revive_after_move(pk: int, uuid: str, wait: float = MOVE_MARK_WAIT) -> list[str]:
    """Take off the mark Notes puts on a lone tag when it moves a note.

    Moving a note through AppleScript makes Notes mark for deletion a tag no
    other note holds: the note keeps its tag, but the tag leaves the Tags list,
    and its record is purged once the mark uploads. Seen with
    `notekit move` both ways in a live run, the mark still there 30 seconds
    on. The helper's `revive-tags` takes the mark off, and the revived record
    uploads on its own; only another move marks it again.

    Returns lines to print: none when nothing was marked, a WARNING when a
    mark could not be taken off.
    """
    from . import replica, write_native

    with Store() as store:
        names = measure(store, store.note_by_pk(pk)).hashtags
        account = write_native.account_of(store, pk)
    if not names:
        return []
    deadline = time.time() + wait
    marked = write_native.marked_tags(names)
    while not marked and time.time() < deadline:
        time.sleep(1)
        marked = write_native.marked_tags(names)
    if not marked:
        return []

    def warning(why: str) -> list[str]:
        return [
            f"WARNING: Notes marked {tags.phrase(marked)} for deletion at the move, "
            f"which drops it from the Tags list on every device, and notekit could "
            f"not take the mark off: {why}. Delete the tag in the note and press "
            f"Undo to bring it back."
        ]

    if not account:
        return warning("the note's account could not be found")
    problems = write_native.preflight()
    if problems:
        return warning("; ".join(problems))
    replicas = replica.Replicas()
    try:
        with replicas.locked():
            replica_id, _ = replicas.for_note(account, uuid, None)
            result = write_native.revive_tags(uuid, replica_id, marked)
    except write_native.NativeError as exc:
        return warning(str(exc))
    still = write_native.marked_tags(names)
    if still:
        return warning(f"{tags.phrase(still)} still marked after the revive")
    revived = result.get("revived", []) or marked
    return [f"Notes marked {tags.phrase(revived)} for deletion at the move; revived"]
