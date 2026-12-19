"""Read-only access to the Apple Notes Core Data store.

This is the authoritative layer. AppleScript cannot tell a smart folder from a
real one, cannot see internal note-links at all, and returns note bodies with
attachments inlined as base64, which is how a 22 KB note becomes a 3.8 MB read.
The database answers all three correctly and cheaply.

Never opened in place. Every read works on a temp copy of the database plus its
-wal and -shm sidecars, so the snapshot is internally consistent and the live
store is never held open by us.
"""

from __future__ import annotations

import gzip
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import protobuf

STORE = Path.home() / (
    "Library/Group Containers/group.com.apple.notes/NoteStore.sqlite"
)

# Apple's Core Data epoch is 2001-01-01, not 1970-01-01.
APPLE_EPOCH_OFFSET = 978307200

# Inline text attachments live in ZTYPEUTI1 rather than ZTYPEUTI. These are the
# ones `body of note` drops silently, which is why D-12 had to harvest the link
# graph from elsewhere.
INLINE_LINK = "com.apple.notes.inlinetextattachment.link"
INLINE_HASHTAG = "com.apple.notes.inlinetextattachment.hashtag"
INLINE_MENTION = "com.apple.notes.inlinetextattachment.mention"

RECENTLY_DELETED = "Recently Deleted"

TABLE_UTI = "com.apple.notes.table"
URL_UTI = "public.url"

IMAGE_UTIS = {
    "public.png",
    "public.jpeg",
    "public.heic",
    "public.heif",
    "public.tiff",
    "org.webmproject.webp",
    "com.compuserve.gif",
}


class NotesStoreUnavailable(RuntimeError):
    """The store could not be opened, almost always missing Full Disk Access."""


@dataclass
class Folder:
    pk: int
    name: str
    parent_pk: int | None
    smart: bool
    account_pk: int | None = None

    @property
    def kind(self) -> str:
        return "smart" if self.smart else "folder"


@dataclass
class Attachment:
    pk: int
    note_pk: int
    uti: str | None
    inline_uti: str | None
    title: str | None
    url: str | None
    filename: str | None
    identifier: str | None = None
    alt_text: str | None = None
    token: str | None = None
    #: The attachment's own View As size, `large`, `small` or `medium`, decoded
    #: from its ZMERGEABLEPREFERREDVIEWSIZE register. None when it
    #: has none and displays at its note's `attachment_view`.
    view_size: str | None = None

    @property
    def target_note_uuid(self) -> str | None:
        """For a note-link, the UUID of the note it points at."""
        if not self.is_note_link or not self.token:
            return None
        m = re.search(
            r"applenotes:note/([0-9a-fA-F-]{36})", self.token
        )
        return m.group(1).upper() if m else None

    @property
    def is_image(self) -> bool:
        return self.uti in IMAGE_UTIS

    @property
    def is_url_preview(self) -> bool:
        return self.uti == URL_UTI

    @property
    def is_table(self) -> bool:
        return self.uti == TABLE_UTI

    @property
    def is_note_link(self) -> bool:
        return self.inline_uti == INLINE_LINK

    @property
    def is_hashtag(self) -> bool:
        """A tag: typing makes one, and so does the native helper.

        The row keeps the display name in ZALTTEXT (`#hub`) and an uppercased
        token without the hash in ZTOKENCONTENTIDENTIFIER (`HUB`).
        """
        return self.inline_uti == INLINE_HASHTAG

    @property
    def hashtag_name(self) -> str | None:
        """The tag as the user typed it, `#hub`, or None if this is not a tag."""
        if not self.is_hashtag:
            return None
        if self.alt_text:
            return self.alt_text
        return f"#{self.token.lower()}" if self.token else None


@dataclass
class Note:
    pk: int
    title: str | None
    folder_pk: int | None
    trashed: bool
    created: float | None
    modified: float | None
    snippet: str | None = None
    attachments: list[Attachment] = field(default_factory=list)
    #: What View > Attachment View > Set All set, ZATTACHMENTVIEWTYPE: the size
    #: every attachment without one of its own displays at.
    attachment_view: str = "large"

    @property
    def applescript_id(self) -> str | None:
        """Reconstructed only when the store id is known; see Store.note_ids()."""
        return getattr(self, "_as_id", None)


def _copy_store(src: Path) -> Path:
    """Copy the store and its sidecars into a temp dir and return the copy."""
    if not src.exists():
        raise NotesStoreUnavailable(f"Notes database not found at {src}")
    tmp = Path(tempfile.mkdtemp(prefix="notekit-store-"))
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(src) + suffix)
        if candidate.exists():
            try:
                shutil.copy2(candidate, tmp / candidate.name)
            except PermissionError as exc:
                shutil.rmtree(tmp, ignore_errors=True)
                raise NotesStoreUnavailable(
                    "Cannot read the Notes database. Grant Full Disk Access to "
                    "your terminal in System Settings > Privacy & Security."
                ) from exc
    return tmp / src.name


class Store:
    """A consistent point-in-time snapshot of the Notes database."""

    def __init__(self, path: Path | None = None):
        self._src = Path(path) if path else STORE
        self._copy: Path | None = None
        self._conn: sqlite3.Connection | None = None
        self._account_columns: dict[str, str | None] = {}

    def __enter__(self) -> "Store":
        self._copy = _copy_store(self._src)
        self._conn = sqlite3.connect(self._copy)
        self._conn.row_factory = sqlite3.Row
        return self

    def __exit__(self, *exc) -> None:
        if self._conn is not None:
            self._conn.close()
        if self._copy is not None:
            shutil.rmtree(self._copy.parent, ignore_errors=True)

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Store must be used as a context manager")
        return self._conn

    # ---- structure ----------------------------------------------------

    def account_column(self, entity: str, fallback: str) -> str:
        """The ZACCOUNTn column that holds an entity's account (ICNote,
        ICFolder). Core Data numbers these columns from the model, and the
        number moves between macOS builds: a folder's was ZACCOUNT3, and is
        ZACCOUNT8 on 26B131. So it is read from the rows, as the column whose
        values point at account rows, and the fallback is used only when no
        row says."""
        if entity not in self._account_columns:
            ents = {r[0]: r[1] for r in self.conn.execute(
                "SELECT Z_NAME, Z_ENT FROM Z_PRIMARYKEY")}
            cols = [r[1] for r in self.conn.execute("PRAGMA table_info(ZICCLOUDSYNCINGOBJECT)")
                    if re.fullmatch(r"ZACCOUNT\d*", r[1])]
            best, found = 0, None
            for col in cols:
                n = self.conn.execute(
                    f"SELECT COUNT(*) FROM ZICCLOUDSYNCINGOBJECT x "
                    f"JOIN ZICCLOUDSYNCINGOBJECT a ON a.Z_PK = x.{col} "
                    "WHERE x.Z_ENT = ? AND a.Z_ENT = ?",
                    (ents.get(entity), ents.get("ICAccount"))).fetchone()[0]
                if n > best:
                    best, found = n, col
            self._account_columns[entity] = found
        return self._account_columns[entity] or fallback

    def folders(self) -> dict[int, Folder]:
        """Real and smart folders, excluding deleted ones.

        ZMARKEDFORDELETION *is* the signal for a folder, unlike for a note where
        it stays 0 and the note simply moves to Recently Deleted. A deleted
        folder's row lingers, and counting it produced a false ambiguity when
        resolving a folder by name.
        """
        account = self.account_column("ICFolder", "ZACCOUNT3")
        rows = self.conn.execute(
            f"""
            SELECT Z_PK, ZTITLE2, ZPARENT, ZSMARTFOLDERQUERYJSON, {account} AS ACCOUNT
              FROM ZICCLOUDSYNCINGOBJECT
             WHERE ZTITLE2 IS NOT NULL
               AND ZFOLDERTYPE IS NOT NULL
               AND COALESCE(ZMARKEDFORDELETION, 0) = 0
            """
        ).fetchall()
        return {
            r["Z_PK"]: Folder(
                pk=r["Z_PK"],
                name=r["ZTITLE2"],
                parent_pk=r["ZPARENT"],
                smart=r["ZSMARTFOLDERQUERYJSON"] is not None,
                account_pk=r["ACCOUNT"],
            )
            for r in rows
        }

    def folder_path(self, folders: dict[int, Folder], pk: int | None) -> str:
        """Slash-joined path, walking parents. Cycle-safe."""
        parts: list[str] = []
        seen: set[int] = set()
        while pk is not None and pk in folders and pk not in seen:
            seen.add(pk)
            parts.append(folders[pk].name)
            pk = folders[pk].parent_pk
        return "/".join(reversed(parts))

    # ---- notes --------------------------------------------------------

    def notes(self, include_trashed: bool = False) -> list[Note]:
        rows = self.conn.execute(
            """
            SELECT n.Z_PK, n.ZTITLE1, n.ZFOLDER, n.ZMARKEDFORDELETION,
                   n.ZCREATIONDATE1, n.ZMODIFICATIONDATE1, n.ZSNIPPET,
                   n.ZATTACHMENTVIEWTYPE
              FROM ZICCLOUDSYNCINGOBJECT n
              JOIN ZICNOTEDATA d ON d.ZNOTE = n.Z_PK
            """
        ).fetchall()
        out = []
        for r in rows:
            trashed = bool(r["ZMARKEDFORDELETION"])
            if trashed and not include_trashed:
                continue
            out.append(
                Note(
                    pk=r["Z_PK"],
                    title=r["ZTITLE1"],
                    folder_pk=r["ZFOLDER"],
                    trashed=trashed,
                    created=_apple_time(r["ZCREATIONDATE1"]),
                    modified=_apple_time(r["ZMODIFICATIONDATE1"]),
                    snippet=r["ZSNIPPET"],
                    attachment_view=protobuf.note_view_size(r["ZATTACHMENTVIEWTYPE"]),
                )
            )
        return out

    def attachments(self, note_pk: int | None = None) -> list[Attachment]:
        """All attachments on a note, both kinds.

        Two different foreign keys are in play and missing the second one hides
        every internal note-link. ICAttachment rows (images, URL previews,
        tables) hang off ZNOTE. ICInlineAttachment rows (note-links, hashtags,
        mentions) hang off ZNOTE1. `body of note` returns neither kind faithfully
        and the inline kind not at all, which is what D-12 was written about.
        """
        sql = """
            SELECT Z_PK, Z_ENT,
                   COALESCE(ZNOTE, ZNOTE1) AS OWNER,
                   ZTYPEUTI, ZTYPEUTI1, ZTITLE, ZURLSTRING, ZFILENAME,
                   ZIDENTIFIER, ZALTTEXT, ZTOKENCONTENTIDENTIFIER,
                   ZMERGEABLEPREFERREDVIEWSIZE
              FROM ZICCLOUDSYNCINGOBJECT
             WHERE (ZTYPEUTI IS NOT NULL OR ZTYPEUTI1 IS NOT NULL)
               AND COALESCE(ZNOTE, ZNOTE1) IS NOT NULL
               AND COALESCE(ZMARKEDFORDELETION, 0) = 0
        """
        params: tuple = ()
        if note_pk is not None:
            sql += " AND COALESCE(ZNOTE, ZNOTE1) = ?"
            params = (note_pk,)
        return [
            Attachment(
                pk=r["Z_PK"],
                note_pk=r["OWNER"],
                uti=r["ZTYPEUTI"],
                inline_uti=r["ZTYPEUTI1"],
                title=r["ZTITLE"],
                url=r["ZURLSTRING"],
                filename=r["ZFILENAME"],
                identifier=r["ZIDENTIFIER"],
                alt_text=r["ZALTTEXT"],
                token=r["ZTOKENCONTENTIDENTIFIER"],
                view_size=protobuf.view_size(r["ZMERGEABLEPREFERREDVIEWSIZE"]),
            )
            for r in self.conn.execute(sql, params).fetchall()
        ]

    def with_attachments(self, include_trashed: bool = False) -> list[Note]:
        notes = self.notes(include_trashed=include_trashed)
        by_pk = {n.pk: n for n in notes}
        for att in self.attachments():
            note = by_pk.get(att.note_pk)
            if note is not None:
                note.attachments.append(att)
        return notes

    def live_notes(self) -> list[Note]:
        """The real note set, with attachments.

        A note is live when it sits in a real folder that is not Recently
        Deleted. Three separate traps here:

          * the store holds tombstone rows with no title and no folder, 60 of
            them, which must not be counted;
          * smart folders duplicate their members, which is why AppleScript's own
            enumeration returns 105 rows for 90 notes;
          * ZMARKEDFORDELETION is NOT how a user-deleted note is marked. It stays
            0 and the note simply moves to Recently Deleted, so filtering on the
            flag alone silently counts deleted notes as live.
        """
        folders = self.folders()
        real = {
            pk
            for pk, f in folders.items()
            if not f.smart and f.name != RECENTLY_DELETED
        }
        return [
            n
            for n in self.with_attachments()
            if not n.trashed and n.folder_pk in real
        ]

    def note_identifier(self, pk: int) -> str | None:
        """The note's own UUID, ZIDENTIFIER, which `applenotes:note/<uuid>` takes.

        Opening that URL moves the app's selection to the note, which `show note
        id` does not. Notes stores the token lowercase and only the
        lowercase form was measured working, so it is returned
        lowercased.
        """
        row = self.conn.execute(
            "SELECT ZIDENTIFIER FROM ZICCLOUDSYNCINGOBJECT WHERE Z_PK = ?", (pk,)
        ).fetchone()
        return row["ZIDENTIFIER"].lower() if row and row["ZIDENTIFIER"] else None

    def note_by_pk(self, pk: int) -> Note | None:
        for n in self.with_attachments(include_trashed=True):
            if n.pk == pk:
                return n
        return None

    # ---- body ---------------------------------------------------------

    def body_blob(self, note_pk: int) -> bytes | None:
        """Decompressed note body protobuf, or None if absent."""
        row = self.conn.execute(
            "SELECT ZDATA FROM ZICNOTEDATA WHERE ZNOTE = ?", (note_pk,)
        ).fetchone()
        if row is None or row["ZDATA"] is None:
            return None
        try:
            return gzip.decompress(row["ZDATA"])
        except OSError:
            return None


def _apple_time(value) -> float | None:
    if value is None:
        return None
    return float(value) + APPLE_EPOCH_OFFSET
