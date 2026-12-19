"""Native text writes: text and links through Notes' own model layer.

The helper's `apply` (protocol 4) replaces ranges of
the note's text with runs of new text, each with its link, in one save, beside
a running Notes.app, and never touches an attachment character. Nothing here
goes through `body of note`, so nothing the body read cannot see (note-link
chips, tags, images, sizes) is put at risk: they are simply not touched.

The check afterwards is equality, not the absence of loss: the text is
exactly the planned text, every character
outside the edited ranges keeps its paragraph style byte for byte, every link
is where the plan puts it, and the oracle finds nothing lost. A failure is
undone by the inverse operations, through the same helper.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser

from . import protobuf
from .db import Store
from .oracle import Oracle, measure

#: The character an attachment holds in a note's text.
OBJECT = protobuf.OBJECT_REPLACEMENT


class NativeTextError(RuntimeError):
    pass


@dataclass
class Run:
    text: str
    link: str | None = None
    style: str | None = None
    #: A new image: the file the helper adds as an attachment, for a run that
    #: is one U+FFFC.
    image: str | None = None
    #: An image taken out by the edit this undoes, put back by identifier.
    attachment: str | None = None

    def as_op(self) -> dict:
        out: dict = {"text": self.text}
        if self.link:
            out["link"] = self.link
        if self.style:
            out["style"] = self.style
        if self.image:
            out["image"] = self.image
        if self.attachment:
            out["attachment"] = self.attachment
        return out


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- HTML in -----------------------------------------------------------

#: Blocks that end a line. Their formatting (a heading, a list) is not
#: carried, so only plain blocks are accepted.
BLOCKS = {"div", "p"}
INLINE = {"span", "a", "br"}


class _Runs(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.runs: list[Run] = []
        self.link: str | None = None
        self.refused: list[str] = []

    def _emit(self, text: str) -> None:
        if not text:
            return
        if self.runs and self.runs[-1].link == self.link:
            self.runs[-1].text += text
        else:
            self.runs.append(Run(text, self.link))

    def _ends_line(self) -> bool:
        return not self.runs or self.runs[-1].text.endswith("\n")

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "a":
            href = dict(attrs).get("href")
            if not href:
                self.refused.append("an <a> without an href")
            self.link = href
        elif tag == "br":
            self._emit("\n")
        elif tag in BLOCKS:
            if not self._ends_line():
                self._emit("\n")
        elif tag == "span":
            pass
        elif tag not in self.refused:
            self.refused.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "a":
            self.link = None
        elif tag in BLOCKS and not self._ends_line():
            self._emit("\n")

    def handle_data(self, data):
        if not data.strip("\n\r\t "):
            # Whitespace between tags is the source's layout, not text, unless
            # it is spaces inside a line.
            if "\n" in data or self._ends_line():
                return
        self._emit(data.replace("\r\n", "\n").replace("\n", " "))


def runs_from_html(source: str) -> list[Run]:
    """The text and links an HTML fragment holds, as runs.

    Accepts `div`, `p`, `br`, `span` and `a href`: a native write carries text
    and links, so any other element (a heading, a list, bold) is refused rather
    than dropped. One final line break is left off, since appending a
    paragraph adds its own.
    """
    parser = _Runs()
    parser.feed(source)
    parser.close()
    if parser.refused:
        raise NativeTextError(
            "a native write carries text and links only, and this holds "
            + ", ".join(f"<{t}>" if t.isalnum() else t for t in parser.refused)
            + ". Use the headless or paste path for formatting."
        )
    runs = [r for r in parser.runs if r.text]
    if runs and runs[-1].text.endswith("\n"):
        runs[-1].text = runs[-1].text[:-1]
        if not runs[-1].text:
            runs.pop()
    for run in runs:
        if protobuf.OBJECT_REPLACEMENT in run.text:
            raise NativeTextError("the text holds U+FFFC, which only an attachment may")
    return runs


# ---- planning ----------------------------------------------------------


@dataclass
class Plan:
    """One native text write: its operations and what the note should hold."""

    before_text: str
    after_text: str
    ops: list[dict]
    #: The ranges of the planned text that are new, in UTF-16 units, so every
    #: other character must keep its paragraph style.
    new_ranges: list[tuple[int, int]] = field(default_factory=list)
    #: (start, length, url) of each link the result holds, in UTF-16 units.
    links_after: list[tuple[int, int, str]] = field(default_factory=list)
    #: The inverse, for a rollback: applied to the planned text, it gives back
    #: the text before.
    inverse: list[dict] = field(default_factory=list)
    #: The ranges of the text before that the plan deletes or replaces, in
    #: UTF-16 units: every other character of it must still be there, with
    #: its style.
    old_ranges: list[tuple[int, int]] = field(default_factory=list)
    #: Per line of the planned text, its checklist state (see native_ws), when
    #: the plan was made with them; then a ticked item's state is checked
    #: line by line, and left out of the style comparison.
    checks_after: list[bool | None] | None = None
    #: The inverse as a plan of its own, when the planner made one, so a
    #: rollback is verified the way the write was. A deleted line comes back
    #: with a fresh paragraph style, so its bytes cannot match the original's.
    inverse_plan: "Plan | None" = None
    #: The UTF-16 ranges, before and after, of each paragraph the plan turns
    #: into a checklist item or back: its style changes as a whole, so it is
    #: left out of the style comparison and its state checked line by line.
    restyled_old: list[tuple[int, int]] = field(default_factory=list)
    restyled_new: list[tuple[int, int]] = field(default_factory=list)
    #: How many images the plan adds and takes out.
    images_added: int = 0
    images_removed: int = 0

    @property
    def added(self) -> str:
        return "".join(self.after_text[utf16_slice(self.after_text, a, b)]
                       for a, b in self.new_ranges)


def utf16_slice(text: str, start: int, end: int) -> slice:
    """A Python slice for UTF-16 offsets [start, end) of `text`."""
    units = 0
    begin = None
    for i, ch in enumerate(text):
        if units == start and begin is None:
            begin = i
        if units == end:
            return slice(begin if begin is not None else i, i)
        units += 2 if ord(ch) > 0xFFFF else 1
    return slice(begin if begin is not None else len(text), len(text))


#: The file types a new image may have: those notekit counts as images
#: (db.IMAGE_UTIS), so the check that follows the write counts it too.
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff", ".webp",
                  ".gif"}


def image_file_problem(path: str) -> str | None:
    """Why a file cannot go in as a new image, or None when it can."""
    from pathlib import Path

    p = Path(path).expanduser()
    if not p.is_file():
        return f"a new image's file does not exist: {path}"
    if p.suffix.lower() not in IMAGE_SUFFIXES:
        return (f"{p.name} is not a PNG, JPEG, HEIC, HEIF, TIFF, WebP or GIF image, the "
                "kinds notekit checks after a write")
    return None


def image_runs(paths: list[str]) -> list[Run]:
    """Each image on a line of its own, as body text, for an append."""
    runs: list[Run] = []
    for path in paths:
        problem = image_file_problem(path)
        if problem:
            raise NativeTextError(problem)
    for n, path in enumerate(paths):
        if n:
            runs.append(Run("\n", style="body"))
        runs.append(Run(OBJECT, style="body", image=str(path)))
    return runs


def plan_append(text: str, links: list[protobuf.Link], runs: list[Run]) -> Plan:
    """Add `runs` as new paragraphs at the end of a note holding `text`."""
    if not runs:
        raise NativeTextError("nothing to append")
    at = utf16_len(text)
    lead: list[Run] = []
    if text and not text.endswith("\n"):
        # The new line ends the note's last paragraph, so it takes that
        # paragraph's style; the added text is left to the styler.
        lead = [Run("\n", style="before")]
    added = lead + runs
    if added[-1].text.endswith(OBJECT):
        # Notes ends a note on an attachment with a new line, and adds one when
        # it is missing: the image's paragraph ends here.
        added = added + [Run("\n", style=added[-1].style or "body")]
    added_text = "".join(r.text for r in added)
    after = text + added_text
    links_after = [(lk.start, lk.length, lk.url) for lk in links]
    offset = at
    for run in added:
        n = utf16_len(run.text)
        if run.link:
            links_after.append((offset, n, run.link))
        offset += n
    n_added = utf16_len(added_text)
    if added_text.count(OBJECT) != sum(1 for r in added if r.image or r.attachment):
        raise NativeTextError("an attachment character can only come in as an image")
    return Plan(
        images_added=sum(1 for r in added if r.image or r.attachment),
        before_text=text,
        after_text=after,
        ops=[{"op": "replace", "at": at, "length": 0, "old": "",
              "runs": [r.as_op() for r in added]}],
        new_ranges=[(at, at + n_added)],
        links_after=links_after,
        inverse=[{"op": "replace", "at": at, "length": n_added, "old": added_text,
                  "runs": []}],
    )


# ---- verifying ---------------------------------------------------------


def _merged_links(links: list[protobuf.Link]) -> list[tuple[int, int, str]]:
    """Adjacent runs with one URL are one link: Notes splits a link where its
    characters' edit timestamps differ."""
    out: list[tuple[int, int, str]] = []
    for lk in links:
        if out and out[-1][2] == lk.url and out[-1][0] + out[-1][1] == lk.start:
            start, length, url = out[-1]
            out[-1] = (start, length + lk.length, url)
        else:
            out.append((lk.start, lk.length, lk.url))
    return out


def _shared_identities(text: str, styles: list[bytes]) -> set[bytes]:
    """The paragraph identities more than one paragraph of the text holds."""
    seen: set[bytes] = set()
    shared: set[bytes] = set()
    at = 0
    for line in text.split("\n"):
        if at < len(styles):
            ident = protobuf.paragraph_uuid(styles[at])
            if ident is not None:
                (shared if ident in seen else seen).add(ident)
        at += utf16_len(line) + 1
    return shared


def _kept(styles: list[bytes], new_ranges: list[tuple[int, int]]) -> list[bytes]:
    """The styles of every character outside the new ranges, in order."""
    out = []
    i = 0
    for start, end in sorted(new_ranges):
        out.extend(styles[i:start])
        i = max(i, end)
    out.extend(styles[i:])
    return out


def _kept_at(length: int, new_ranges: list[tuple[int, int]]) -> list[int]:
    """The position of each style _kept returns, in the same order."""
    out: list[int] = []
    i = 0
    for start, end in sorted(new_ranges):
        out.extend(range(i, min(start, length)))
        i = max(i, end)
    out.extend(range(i, length))
    return out


_STYLE_FIELDS = {1: "type", 2: "alignment", 3: "writing direction", 4: "indent",
                 5: "checklist", 6: "hints", 8: "block quote", 9: "identity"}


def _resolved_directions(old: list[bytes], new: list[bytes]) -> None:
    """Notes.app resolves a paragraph's natural writing direction to an
    explicit one on its own, while it holds the note open, as a live run
    showed. Where that is the only difference, it is not a change."""
    if len(old) != len(new):
        return
    for n, (x, y) in enumerate(zip(old, new)):
        if (x != y and protobuf.writing_direction(x) is None
                and protobuf.without_direction(x) == protobuf.without_direction(y)):
            new[n] = x


def _style_change(text: str, at: int, old: bytes, new: bytes) -> str:
    """Which line a changed style is on, and which of its fields changed."""
    line, units = 0, 0
    for ch in text:
        if units >= at:
            break
        units += 2 if ord(ch) > 0xFFFF else 1
        if ch == "\n":
            line += 1
    a, b = protobuf._fields(old or b""), protobuf._fields(new or b"")
    fields = [_STYLE_FIELDS.get(f, f"field {f}") for f in sorted(set(a) | set(b))
              if a.get(f) != b.get(f)]
    return f"line {line + 1}, its {', '.join(map(str, fields)) or 'style'}"


def mixed_paragraphs(text: str, styles: list[bytes]) -> list[int]:
    """The UTF-16 start of each paragraph whose characters do not share one
    style, or that has a character with none. Notes writes neither: every
    paragraph of every note on this account has exactly one."""
    out = []
    start = 0
    units = 0
    for ch in text + "\n":
        n = 2 if ord(ch) > 0xFFFF else 1
        if ch == "\n":
            end = min(units + 1, len(styles))
            span = styles[start:end]
            if span and (len(set(span)) > 1 or not all(span)):
                out.append(start)
            start = units + 1
        units += n
    return out


def check(plan: Plan, before_blob: bytes, after_blob: bytes,
          before: Oracle, after: Oracle) -> list[str]:
    """Every way the note differs from the plan. Empty when it matches."""
    problems = []
    text = protobuf.note_text(after_blob)
    if text != plan.after_text:
        problems.append("the text is not the planned text")
    else:
        old_styles = protobuf.paragraph_styles(before_blob)
        new_styles = protobuf.paragraph_styles(after_blob)
        kept_new = _kept(new_styles, plan.new_ranges + plan.restyled_new)
        kept_old = _kept(old_styles, plan.old_ranges + plan.restyled_old)
        if plan.checks_after is not None:
            from .native_ws import line_checks

            kept_new = [protobuf.without_done(x) for x in kept_new]
            kept_old = [protobuf.without_done(x) for x in kept_old]
            if line_checks(text, new_styles) != plan.checks_after:
                problems.append("a checklist item is not ticked as planned")
        # Notes gives fresh identities to paragraphs that shared one, around
        # a restyle (setTextStyle) and around lines inserted among them
        # (fixupAfterEditing), as it does for its own edits:
        # only for those, the identity may change, and nothing else of them.
        shared = _shared_identities(plan.before_text, old_styles)
        if shared and len(kept_new) == len(kept_old):
            for n, x in enumerate(kept_old):
                if protobuf.paragraph_uuid(x) in shared:
                    kept_old[n] = protobuf.without_uuid(x)
                    kept_new[n] = protobuf.without_uuid(kept_new[n])
        _resolved_directions(kept_old, kept_new)
        if kept_new != kept_old:
            where = ""
            if len(kept_new) == len(kept_old):
                n = next(i for i, (x, y) in enumerate(zip(kept_old, kept_new)) if x != y)
                at = _kept_at(len(new_styles), plan.new_ranges + plan.restyled_new)[n]
                where = f" ({_style_change(text, at, kept_old[n], kept_new[n])})"
            problems.append("a paragraph outside the edit changed its style" + where)
        elif mixed_paragraphs(text, new_styles) and not mixed_paragraphs(
                plan.before_text, old_styles):
            problems.append("a paragraph's characters do not share one style")
        want = _merged_links([protobuf.Link(s, n, u) for s, n, u in plan.links_after])
        got = _merged_links(protobuf.links(after_blob))
        if got != want:
            problems.append(f"the links are not as planned: {len(got)} found, "
                            f"{len(want)} planned")
    problems += [f"oracle: {p}" for p in before.regressions(
        after, removed_images=plan.images_removed)]
    if plan.images_added or plan.images_removed:
        moved = after.referenced_images - before.referenced_images
        if moved != plan.images_added - plan.images_removed:
            problems.append(f"the note holds {after.referenced_images} image(s), not the "
                            f"{before.referenced_images + plan.images_added - plan.images_removed}"
                            " planned")
    problems += [f"replica: {v}" for v in protobuf.replica_violations(after_blob)]
    return problems


def with_detach(ops: list[dict], blob: bytes) -> list[dict]:
    """The operations with each replace over attachment characters naming
    them, read from the note as it is: what an undo takes out is an image the
    edit added, whose identifier only the saved note knows."""
    at = {a.start: a.identifier for a in protobuf.attachment_runs(blob)}
    out = []
    for op in ops:
        if op.get("op") == "replace" and OBJECT in op.get("old", "") and "detach" not in op:
            units = 0
            names = []
            for ch in op["old"]:
                if ch == OBJECT:
                    names.append(at.get(op["at"] + units))
                units += 2 if ord(ch) > 0xFFFF else 1
            op = {**op, "detach": names}
        out.append(op)
    return out


# ---- writing -----------------------------------------------------------


@dataclass
class Outcome:
    ok: bool
    problems: list[str]
    lines: list[str]


def write(pk: int, plan: Plan, replicas=None, settle: float = 10.0) -> Outcome:
    """Apply `plan` to note `pk`, verify it, and undo it on any mismatch."""
    from . import replica as replica_mod
    from . import write_native

    problems = write_native.preflight()
    if problems:
        raise NativeTextError("; ".join(problems))
    replicas = replicas or replica_mod.Replicas()
    with replicas.locked():
        with Store() as store:
            note = store.note_by_pk(pk)
            uuid = (store.note_identifier(pk) or "").upper()
            account = write_native.account_of(store, pk)
            before_blob = store.body_blob(pk) or b""
            before = measure(store, note)
        if protobuf.note_text(before_blob) != plan.before_text:
            raise NativeTextError("the note changed since the plan was made")
        if not account or not uuid:
            raise NativeTextError("the note's account could not be found")
        replica_id, rotated = replicas.for_note(account, uuid, before_blob)
        write_native.apply(uuid, replica_id, sha256(plan.before_text),
                           sha256(plan.after_text), plan.ops)
        after_blob, after = _settled(pk, plan.after_text, settle)
        problems = check(plan, before_blob, after_blob, before, after)
        lines = [f"replica rotated: {rotated}"] if rotated else []
        if not problems:
            replicas.record(account, uuid, after_blob)
            return Outcome(True, [], lines)
        lines += _undo(pk, uuid, replica_id, plan, before_blob, before, settle, after_blob,
                       after)
        return Outcome(False, problems, lines)


@dataclass
class Created:
    ok: bool
    pk: int | None
    identifier: str
    problems: list[str]
    lines: list[str]


def create(folder_pk: int, runs: list[Run], text: str, checks: list | None,
           replicas=None, settle: float = 15.0) -> Created:
    """A new note through Notes' own factory, verified from the database.

    On any mismatch the new note goes to Recently Deleted, the only undo for
    a note that did not exist before; notekit never deletes one for good.
    """
    from . import ids, ops, write_native
    from . import replica as replica_mod
    from .native_ws import line_checks

    problems = write_native.preflight()
    if problems:
        raise NativeTextError("; ".join(problems))
    replicas = replicas or replica_mod.Replicas()
    with replicas.locked():
        with Store() as store:
            folder, account = write_native.folder_identity(store, folder_pk)
            store_uuid = ids.store_uuid(store)
        if not folder or not account:
            raise NativeTextError("the folder or its account could not be found")
        # The replica is bound to the account; a new note has no clock yet.
        replica_id, rotated = replicas.for_note(account, "", None)
        result = write_native.create(folder, [r.as_op() for r in runs], sha256(text), replica_id)
        identifier = str(result.get("identifier", "")).upper()
        pk = None
        deadline = time.time() + settle
        while pk is None and time.time() < deadline:
            with Store() as store:
                row = store.conn.execute(
                    "SELECT Z_PK FROM ZICCLOUDSYNCINGOBJECT WHERE ZIDENTIFIER = ?",
                    (identifier,)).fetchone()
            pk = row[0] if row else None
            if pk is None:
                time.sleep(0.5)
        if pk is None:
            return Created(False, None, identifier, ["the new note is not in the database"],
                           ["Check Notes for it."])
        with Store() as store:
            note = store.note_by_pk(pk)
            blob = store.body_blob(pk) or b""
        got = protobuf.note_text(blob)
        styles = protobuf.paragraph_styles(blob)
        problems = []
        if got != text:
            problems.append("the text is not the planned text")
        else:
            want_links = []
            at = 0
            for r in runs:
                n = utf16_len(r.text)
                if r.link:
                    want_links.append(protobuf.Link(at, n, r.link))
                at += n
            if _merged_links(protobuf.links(blob)) != _merged_links(want_links):
                problems.append("the links are not as planned")
            if mixed_paragraphs(got, styles):
                problems.append("a paragraph's characters do not share one style")
            if checks is not None and line_checks(got, styles) != checks:
                problems.append("a checklist item is not as planned")
            first = styles[0] if styles else b""
            if not first.startswith(b"\x08\x00"):
                problems.append("the first line is not in the title style")
        if note is None or note.folder_pk != folder_pk:
            problems.append("the note is not in the folder asked for")
        problems += [f"replica: {v}" for v in protobuf.replica_violations(blob)]
        table = [r for r, _ in protobuf.replica_table(blob)]
        if table and set(table) != {replica_id}:
            problems.append("the note's document holds a replica other than notekit's")
        lines = [f"replica rotated: {rotated}"] if rotated else []
        if not problems:
            replicas.record(account, identifier, blob)
            return Created(True, pk, identifier, [], lines)
        try:
            ops.trash(ids.applescript_id(store_uuid, pk))
            lines.append("rolled back: the new note is in Recently Deleted")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"ROLLBACK FAILED: could not move the new note to Recently "
                         f"Deleted ({exc}). It is p{pk}.")
        return Created(False, pk, identifier, problems, lines)


def _settled(pk: int, want: str, timeout: float) -> tuple[bytes, Oracle]:
    """The note once the database holds the helper's save. The helper is the
    writer, so this is normally at once."""
    deadline = time.time() + timeout
    while True:
        with Store() as store:
            blob = store.body_blob(pk) or b""
            measured = measure(store, store.note_by_pk(pk))
        if protobuf.note_text(blob) == want or time.time() >= deadline:
            return blob, measured
        time.sleep(0.5)


def _undo(pk, uuid, replica_id, plan, before_blob, before, settle,
          after_blob: bytes | None = None, after_oracle: Oracle | None = None) -> list[str]:
    from . import write_native

    with Store() as store:
        now_blob = store.body_blob(pk) or b""
    now = protobuf.note_text(now_blob)
    # An edit that changes no character (ticks, restyles, links) leaves the
    # text as it was: only the whole record says whether it was saved.
    unchanged = (now_blob == before_blob if plan.before_text == plan.after_text
                 else now == plan.before_text)
    if unchanged:
        return ["rolled back: the note was never changed"]
    if now != plan.after_text:
        return ["ROLLBACK NOT ATTEMPTED: the note's text is neither the text before nor "
                "the text planned, so the inverse would not apply. Check the note."]
    with Store() as store:
        inverse = with_detach(plan.inverse, store.body_blob(pk) or b"")
    try:
        write_native.apply(uuid, replica_id, sha256(plan.after_text),
                           sha256(plan.before_text), inverse)
    except write_native.NativeError as exc:
        return [f"ROLLBACK FAILED: {exc}. Check the note."]
    blob, after = _settled(pk, plan.before_text, settle)
    if protobuf.note_text(blob) != plan.before_text:
        return ["ROLLBACK INCOMPLETE: the text is not back as it was. Check the note."]
    if plan.inverse_plan is not None and after_blob is not None and after_oracle is not None:
        # The undo starts from the saved edit, so that is what it is measured
        # against; then the note must also be back as it was before the edit.
        left = check(plan.inverse_plan, after_blob, blob, after_oracle, after)
        left += [f"oracle: {p}" for p in before.regressions(after)
                 if f"oracle: {p}" not in left]
        if after.referenced_images != before.referenced_images:
            left.append(f"the note holds {after.referenced_images} image(s), not the "
                        f"{before.referenced_images} it held before")
        if left:
            return ["rolled back the text, but " + "; ".join(left)]
        return ["rolled back: the text, links, styles and checklist states are as they were"]
    left = before.regressions(after)
    was, now = protobuf.paragraph_styles(before_blob), protobuf.paragraph_styles(blob)
    _resolved_directions(was, now)
    styles = was == now
    if left or not styles:
        return ["rolled back the text, but " + "; ".join(
            left + ([] if styles else ["a paragraph's style is not back"]))]
    return ["rolled back: the text, links and styles are as they were"]


def await_upload(pk: int) -> list[str]:
    """Wait for Notes to upload, as the native finisher does."""
    from . import write_native

    launched = False
    if not write_native.notes_running():
        write_native.launch_notes()
        launched = True
    if not write_native.wait_for_upload(pk):
        return ["verified locally, upload pending: Notes.app uploads it on its own, "
                "which can take a few minutes. `notekit inspect` shows when it has."]
    out = ["uploaded: iCloud has the change"]
    if launched:
        write_native.quit_notes()
    return out
