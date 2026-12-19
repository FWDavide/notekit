"""The fidelity oracle.

Every previous attempt at verifying a write in this codebase counted `href=` in
the note body read back through AppleScript. That channel returns zero hrefs for
links stored as attributed-string attributes even when they are live in the app,
so the check reports failure on success and cannot be trusted either way. It is
part of why the restore path was never proven.

This oracle reads the database instead, which is the channel the write is not
going through. It is therefore independent of the mechanism under test, which is
the only property that makes it worth anything.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass, field

from . import protobuf, sizes
from .db import Note, Store


@dataclass
class Oracle:
    """A measurement of one note, comparable before and after a write."""

    note_pk: int
    title: str | None
    folder_pk: int | None
    trashed: bool
    text_sha256: str
    text_length: int
    anchors: int
    attachments: int
    images: int
    url_previews: int
    tables: int
    note_links: int
    note_link_targets: list[str] = field(default_factory=list)
    referenced_attachments: int = 0
    note_links_in_body: int = 0
    hashtags_in_body: int = 0
    #: Images that are BOTH a recognised image type and still anchored in the
    #: text. A headless write leaves the old attachment row in place while
    #: dropping its anchor and adding an unrenderable `public.data` one, so
    #: counting rows alone reports no loss when the image has in fact gone.
    referenced_images: int = 0
    #: The names of the tags anchored in the text, sorted, one entry per
    #: occurrence. `hashtags_in_body` says how many there are and cannot say
    #: which: a write that drops `#hub` and leaves a stray `#prj` behind keeps
    #: the count and loses the tag. Defaulted so a snapshot's oracle.json from
    #: before this field existed still loads.
    hashtags: list[str] = field(default_factory=list)
    #: The View As size of each image and link preview anchored in the text, in
    #: text order: `large`, `small` or `medium`. A paste recreates
    #: every attachment at the default, so a size can change while every count
    #: above holds. Reported by `sizes.changes`, never counted as a regression:
    #: a rollback goes through the same paste and could not do better. Defaulted
    #: so an older snapshot's oracle.json still loads.
    view_sizes: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    def diff(self, other: "Oracle") -> dict[str, tuple]:
        """Fields that changed, as {field: (before, after)}."""
        a, b = asdict(self), asdict(other)
        return {k: (a[k], b[k]) for k in a if a[k] != b[k]}

    def regressions(
        self,
        after: "Oracle",
        intended_hashtags: list[str] | None = None,
        intended_links: list[str] | None = None,
        removed_images: int = 0,
    ) -> list[str]:
        """Changes that mean loss. An edit may legitimately change the text.

        Anything structural going *down* is loss, and is what triggers rollback.

        `intended_hashtags` is the tag set a working set asks for. Given it, tags
        are checked against what was intended rather than against the before
        state, so deleting a tag placeholder on purpose is not loss and losing
        one that was kept still is. Each tag removed on purpose also takes one
        attachment character out of the text, so the counts below are allowed
        to fall by exactly that many and no more.

        `intended_links` does the same for note-link chips: the UUIDs of the
        notes the working set still links to.

        `removed_images` is how many images an edit takes out on purpose.
        """
        out = []
        expected_tags = self.hashtags if intended_hashtags is None else intended_hashtags
        # Case-insensitive, as Notes is: retyping a tag in another case is
        # stored under the existing tag's name.
        fold = lambda names: Counter(n.casefold() for n in names)  # noqa: E731
        removed = sum((fold(self.hashtags) - fold(expected_tags)).values())
        expected_links = (
            self.note_link_targets if intended_links is None else intended_links
        )
        up = lambda xs: Counter(x.upper() for x in xs)  # noqa: E731
        unlinked = sum((up(self.note_link_targets) - up(expected_links)).values())
        # Counted from the body, not the attachment table. Rows outlive the
        # anchor that referenced them: this account has one orphaned link
        # preview and three orphaned note-links, all of which would make a
        # table-based count read as loss when nothing was lost.
        for field_name, allowance in (
            ("anchors", removed + unlinked + removed_images),
            ("referenced_attachments", removed + unlinked + removed_images),
            ("note_links_in_body", unlinked),
            ("hashtags_in_body", removed),
            ("referenced_images", removed_images),
        ):
            before, now = getattr(self, field_name), getattr(after, field_name)
            if now < before - allowance:
                out.append(f"{field_name}: {before} -> {now}")
        lost = up(expected_links) - up(after.note_link_targets)
        if lost:
            out.append(f"note-link targets lost: {sorted(lost.elements())}")
        # A multiset, not a set: a note can carry `#hub` twice, and losing one
        # of the two is still losing a tag.
        lost_tags = fold(expected_tags) - fold(after.hashtags)
        if lost_tags:
            out.append(f"tags lost: {sorted(lost_tags.elements())}")
        if after.trashed and not self.trashed:
            out.append("note was trashed")
        return out


def measure(store: Store, note: Note) -> Oracle:
    blob = store.body_blob(note.pk)
    facts = protobuf.parse(blob) if blob else protobuf.BodyFacts.empty()
    identifiers = {a.identifier for a in note.attachments if a.identifier}
    return Oracle(
        note_pk=note.pk,
        title=note.title,
        folder_pk=note.folder_pk,
        trashed=note.trashed,
        text_sha256=hashlib.sha256(facts.text.encode("utf-8")).hexdigest(),
        text_length=facts.text_length,
        anchors=facts.anchors,
        attachments=len(note.attachments),
        images=sum(1 for a in note.attachments if a.is_image),
        url_previews=sum(1 for a in note.attachments if a.is_url_preview),
        tables=sum(1 for a in note.attachments if a.is_table),
        note_links=sum(1 for a in note.attachments if a.is_note_link),
        note_link_targets=sorted(
            a.target_note_uuid
            for a in note.attachments
            if a.is_note_link and a.target_note_uuid
        ),
        referenced_attachments=len(facts.uuids & identifiers),
        referenced_images=sum(
            1
            for a in note.attachments
            if a.is_image and a.identifier and a.identifier in facts.uuids
        ),
        note_links_in_body=facts.inline_links,
        hashtags_in_body=facts.inline_hashtags,
        # Only tags whose identifier is still in the body. Rows outlive their
        # anchors, the same as the note-links above, and a tag that is no longer
        # in the text is a leftover rather than content.
        hashtags=sorted(
            a.hashtag_name
            for a in note.attachments
            if a.is_hashtag
            and a.hashtag_name
            and a.identifier
            and a.identifier in facts.uuids
        ),
        view_sizes=[s.size for s in sizes.located(note, blob)],
    )


def measure_pk(store: Store, note_pk: int) -> Oracle | None:
    note = store.note_by_pk(note_pk)
    return measure(store, note) if note else None
