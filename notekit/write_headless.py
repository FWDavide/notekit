"""The reconstructive headless write.

One `set body` call, composed from a body that has had its links put back from
the database. Never a read-modify-write, because that is the operation that
destroys links.

What this refuses to do, and why each refusal exists:

  * any note holding images, tables or link previews. A real 86 KB PNG written
    through `set body` becomes an unrenderable `public.data` attachment and
    leaves the body. Measured, not assumed.
  * any note holding internal note-links. An `applenotes:note/<uuid>` href does
    not recreate one, so they cannot be written back at all.
  * any note holding tags. The body read returns a tag as a line break and a
    written `#name` is plain text, so the write replaces each tag with a line
    break. See `tags.py`.
  * any note where a link in the database could not be located in the body.
    10 of the account's 372 links are in this position. Writing anyway would
    delete exactly the thing this module exists to preserve.
  * any note whose body read back empty when the app says it is not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import protobuf, reconstruct, tags
from .classify import Path as WritePath
from .classify import Risk, classify
from .db import Note, Store
from .oracle import Oracle, measure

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


@dataclass
class Plan:
    """What a write would do, before it does it."""

    note_pk: int
    title: str | None
    body: str
    before: Oracle
    links_total: int = 0
    links_restored: int = 0
    links_already: int = 0
    links_missed: list = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return not self.refusals

    def describe(self) -> list[str]:
        out = [
            f"note      p{self.note_pk}  {self.title!r}",
            f"links     {self.links_total} in the database, "
            f"{self.links_restored} restored into the body, "
            f"{self.links_already} already anchored, "
            f"{len(self.links_missed)} not located",
        ]
        for link in self.links_missed[:5]:
            out.append(f"            not located: {link.url[:64]}")
        if len(self.links_missed) > 5:
            out.append(f"            and {len(self.links_missed) - 5} more")
        return out


def plan_write(
    store: Store,
    note: Note,
    new_body: str,
    allow_link_loss: bool = False,
    tags_handled: bool = False,
    links_handled: bool = False,
) -> Plan:
    """Work out whether this write is safe, and what body it would send.

    `tags_handled` says the caller writes a body carrying tag markers and types
    the tags back afterwards (`write_tags`). Without it a tagged note is refused,
    because the body alone would replace every tag with a line break.
    `links_handled` says the same for note-link chips, which only the native
    finisher puts back (`chips.py`).
    """
    before = measure(store, note)
    cls = classify(note)
    plan = Plan(
        note_pk=note.pk,
        title=note.title,
        body=new_body,
        before=before,
    )

    # Named, not just counted, so the refusal says what the write would have
    # cost. Checked from the oracle, which only counts tags still in the text.
    if before.hashtags and not tags_handled:
        plan.refusals.append(f"tagged: {tags.refusal(before.hashtags)}")

    if cls.path is WritePath.REFUSE:
        plan.refusals.append(f"{cls.primary.value}: {cls.reason}")
        return plan

    if (cls.primary is Risk.LINKED or before.note_links) and not links_handled:
        plan.refusals.append(
            f"this note holds {before.note_links} internal note-link(s), which "
            f"cannot be written back by any headless route. Editing it would "
            f"delete them."
        )

    if before.images or before.tables or before.url_previews:
        plan.refusals.append(
            f"this note holds {before.images} image(s), {before.tables} table(s) "
            f"and {before.url_previews} link preview(s). A set body write turns "
            f"images into unrenderable attachments and flattens previews."
        )

    blob = store.body_blob(note.pk)
    links = protobuf.links(blob) if blob else []
    text = protobuf.note_text(blob) if blob else ""

    result = reconstruct.restore_links(new_body, links, text)
    # After the links, so their text still matches. A set body collapses a run
    # of spaces to one, as HTML does, and nothing would notice.
    plan.body = reconstruct.keep_space_runs(result.body)
    plan.links_total = len(links)
    plan.links_restored = result.placed
    plan.links_already = result.already_linked
    plan.links_missed = result.missed

    if result.missed and not allow_link_loss:
        plan.refusals.append(
            f"{len(result.missed)} link(s) in the database could not be located "
            f"in the body, so writing would delete them. Pass "
            f"--allow-link-loss only if that is genuinely acceptable."
        )

    return plan


def rollback(note_id: str, snapshot_dir: Path, scratch: Path) -> list:
    """Put a snapshot back with `set body`, links and runs of spaces included.

    The snapshot body came through the lossy read, so it holds no links:
    writing it back as it stands, as this rollback once did, undid a
    regression by deleting every hyperlink in the note, as the paste rollback
    once did too. Like that one it never refuses: it restores
    what it can and returns the links it could not place, for the caller to
    name.
    """
    from . import snapshot

    body = (snapshot_dir / "body.html").read_text(encoding="utf-8")
    links, text = snapshot.load_links(snapshot_dir)
    result = reconstruct.restore_links(body, links, text)
    apply_write(note_id, reconstruct.keep_space_runs(result.body), scratch)
    return result.missed


def apply_write(note_id: str, body: str, scratch: Path) -> None:
    """Send the body. One call, no read-modify-write."""
    from . import osa

    scratch.parent.mkdir(parents=True, exist_ok=True)
    scratch.write_text(body, encoding="utf-8")
    osa.run(SET_BODY, [note_id, str(scratch)])
