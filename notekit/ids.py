"""Note addressing.

D-11 was written after a title lookup grabbed the wrong note: titles collide in
this account, and AppleScript's `is` comparison is case-insensitive on top of
that. The Apple Notes tooling in general circulation addresses notes by title
and takes the first match, which is the single defect most likely to destroy
data.

So: nothing here resolves a title to a note silently. `resolve` returns every
match and the caller must deal with ambiguity explicitly.

AppleScript ids have the form

    x-coredata://<store-uuid>/ICNote/p<primary-key>

and the store UUID is in Z_METADATA, so an id can be built from a database row
without asking the app anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .db import Note, Store

ID_RE = re.compile(
    r"^x-coredata://(?P<store>[0-9A-Fa-f-]{36})/ICNote/p(?P<pk>\d+)$"
)


class AmbiguousNote(ValueError):
    """A query matched more than one note. Never resolved by guessing."""

    def __init__(self, query: str, matches: list[Note], store_uuid: str):
        self.query = query
        self.matches = matches
        lines = [f"{len(matches)} notes match {query!r}. Use an id:"]
        for n in matches:
            lines.append(f"  {applescript_id(store_uuid, n.pk)}  {n.title!r}")
        super().__init__("\n".join(lines))


class NoteNotFound(ValueError):
    pass


@dataclass(frozen=True)
class NoteRef:
    pk: int
    store_uuid: str

    @property
    def applescript_id(self) -> str:
        return applescript_id(self.store_uuid, self.pk)


def applescript_id(store_uuid: str, pk: int) -> str:
    return f"x-coredata://{store_uuid}/ICNote/p{pk}"


def store_uuid(store: Store) -> str:
    row = store.conn.execute("SELECT Z_UUID FROM Z_METADATA").fetchone()
    if row is None:
        raise RuntimeError("Z_METADATA has no store UUID")
    return row[0]


def parse_id(value: str) -> int | None:
    """Primary key from a full AppleScript id, or None if it is not one."""
    m = ID_RE.match(value.strip())
    return int(m.group("pk")) if m else None


def resolve(store: Store, query: str) -> NoteRef:
    """Turn an id, a pNNN shorthand, or an exact title into one note.

    Refuses rather than guesses when a title is ambiguous.
    """
    uuid = store_uuid(store)
    query = query.strip()

    pk = parse_id(query)
    if pk is None and re.fullmatch(r"p?\d+", query):
        pk = int(query.lstrip("p"))

    notes = store.live_notes()
    if pk is not None:
        if any(n.pk == pk for n in notes):
            return NoteRef(pk=pk, store_uuid=uuid)
        raise NoteNotFound(f"No live note with primary key {pk}")

    exact = [n for n in notes if (n.title or "") == query]
    if len(exact) == 1:
        return NoteRef(pk=exact[0].pk, store_uuid=uuid)
    if len(exact) > 1:
        raise AmbiguousNote(query, exact, uuid)

    lowered = query.lower()
    loose = [n for n in notes if lowered in (n.title or "").lower()]
    if len(loose) == 1:
        return NoteRef(pk=loose[0].pk, store_uuid=uuid)
    if len(loose) > 1:
        raise AmbiguousNote(query, loose, uuid)
    raise NoteNotFound(f"No live note matches {query!r}")
