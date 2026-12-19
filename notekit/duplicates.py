"""Finding notes that are copies of each other.

Apple Notes duplicates a note under the **same title**. There is no "copy"
suffix, no marker, and the duplicate keeps the original's modification date, so
the two rows are indistinguishable in any listing sorted by name or by date. A
search for a stray copy by name therefore finds nothing, and the account looks
clean while holding two of everything.

That is not hypothetical. A duplicate of a 23,137 character hub note sat in this
account undetected because the check that went looking for it searched titles
for the word "copy".

Two distinct problems, deliberately reported apart:

  * **identical content**, same `text_sha256`. These are real duplicates and one
    of them can go.
  * **title collision**, one exact title on notes whose content differs. Nothing
    to delete here, but `ids.resolve` refuses such a title as ambiguous, so
    every command against it needs an id until the collision is cleared.

Empty notes are excluded from the first group and reported on their own. Four
notes in this account are genuinely empty, they all hash to the sha of the empty
string, and grouping on that alone would report them as one big false duplicate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: sha256 of the empty string, the fingerprint every bodyless note carries.
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


@dataclass(frozen=True)
class Candidate:
    """One live note, reduced to what duplicate detection needs."""

    pk: int
    title: str | None
    folder: str
    text_sha256: str
    text_length: int
    attachments: int
    images: int
    note_links: int
    modified: float | None = None

    @property
    def is_empty(self) -> bool:
        return self.text_length == 0 or self.text_sha256 == EMPTY_SHA


@dataclass
class Group:
    """Notes that share a key, ordered oldest first."""

    key: str
    notes: list[Candidate]

    @property
    def oldest(self) -> Candidate:
        """Lowest primary key, so the earliest of the group in the store.

        `created` is null for most rows in this account and a duplicate inherits
        the original's `modified`, so neither date separates them. The rowid is
        the only ordering left, and it is monotonic.
        """
        return self.notes[0]

    @property
    def extras(self) -> list[Candidate]:
        return self.notes[1:]

    @property
    def identical_attachments(self) -> bool:
        """Whether every note in the group carries the same attachment profile.

        A UI duplicate drops attachment rows that have no anchor left in the
        text. Those are leftovers rather than content, so a mismatch here is
        worth printing but is not evidence that the copy lost anything.
        """
        return len({(n.attachments, n.images, n.note_links) for n in self.notes}) == 1


@dataclass
class Report:
    identical: list[Group] = field(default_factory=list)
    title_collisions: list[Group] = field(default_factory=list)
    empty: list[Candidate] = field(default_factory=list)

    @property
    def total_extra_notes(self) -> int:
        """How many notes could be removed if every identical group kept one."""
        return sum(len(g.extras) for g in self.identical)

    def __bool__(self) -> bool:
        return bool(self.identical or self.title_collisions)


def _grouped(candidates, key) -> list[Group]:
    buckets: dict[str, list[Candidate]] = {}
    for c in candidates:
        buckets.setdefault(key(c), []).append(c)
    groups = [
        Group(k, sorted(v, key=lambda n: n.pk))
        for k, v in buckets.items()
        if len(v) > 1
    ]
    return sorted(groups, key=lambda g: (-len(g.notes), g.key))


def find(candidates: list[Candidate]) -> Report:
    """Split a set of live notes into identical, title-colliding, and empty."""
    empty = sorted((c for c in candidates if c.is_empty), key=lambda n: n.pk)
    bodied = [c for c in candidates if not c.is_empty]

    identical = _grouped(bodied, lambda c: c.text_sha256)

    titled = [c for c in candidates if (c.title or "").strip()]
    collisions = [
        g
        for g in _grouped(titled, lambda c: c.title or "")
        # A title group whose notes all share one body is already reported as an
        # identical group. Only a group holding more than one distinct body adds
        # anything, and that is the case `resolve` cannot disambiguate for you.
        if len({n.text_sha256 for n in g.notes}) > 1
    ]

    return Report(identical=identical, title_collisions=collisions, empty=empty)
