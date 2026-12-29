"""Minimal reader for the Apple Notes body blob.

`ZICNOTEDATA.ZDATA` is a gzipped protobuf holding the note's attributed string.
We do not need a full decoder or a schema, only two things, and both are reachable
by walking length-prefixed fields:

  * the note text, at Document(2) -> Note(3) -> note_text(2). Verified against
    AppleScript, which agrees to within the trailing newline.
  * the attribute records that follow it, which carry attachment UUIDs, link
    targets and inline-attachment UTIs.

What this gives that `body of note` cannot: internal note-links, which the
AppleScript body property drops entirely (D-12), and the set of attachments the
body actually references, which lets an orphaned attachment row be told apart
from real content.

The walker is defensive by design. Any malformed or unexpected field stops the
scan and yields what was found so far, so a schema change in a future macOS
degrades this to "found less" rather than to a wrong answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator

OBJECT_REPLACEMENT = "￼"

UUID_RE = re.compile(
    r"\b[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\b"
)
URL_RE = re.compile(r"https?://[\x21-\x7e]{4,}")

# Inline UTIs are counted as exact substrings rather than by regex. The strings
# are length-prefixed in the protobuf with no terminator, so a trailing [a-z]+
# swallows the next byte: "...link" becomes "...linkh" and never compares equal.

INLINE_LINK = "com.apple.notes.inlinetextattachment.link"
INLINE_HASHTAG = "com.apple.notes.inlinetextattachment.hashtag"
INLINE_MENTION = "com.apple.notes.inlinetextattachment.mention"

_WIRE_LENGTHS = {1: 8, 5: 4}


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while i < len(buf):
        byte = buf[i]
        result |= (byte & 0x7F) << shift
        i += 1
        shift += 7
        if not byte & 0x80:
            return result, i
        if shift > 63:
            break
    raise ValueError("truncated varint")


def _walk(buf: bytes) -> Iterator[tuple[int, int, bytes | int]]:
    """Yield (field_number, wire_type, payload) for one protobuf message."""
    i = 0
    while i < len(buf):
        try:
            key, i = _varint(buf, i)
        except ValueError:
            return
        field, wire = key >> 3, key & 7
        if wire == 0:
            try:
                value, i = _varint(buf, i)
            except ValueError:
                return
            yield field, wire, value
        elif wire == 2:
            try:
                length, i = _varint(buf, i)
            except ValueError:
                return
            if length < 0 or i + length > len(buf):
                return
            yield field, wire, buf[i : i + length]
            i += length
        elif wire in _WIRE_LENGTHS:
            size = _WIRE_LENGTHS[wire]
            if i + size > len(buf):
                return
            yield field, wire, buf[i : i + size]
            i += size
        else:
            return


def _submessage(buf: bytes, field_number: int) -> bytes | None:
    for field, wire, payload in _walk(buf):
        if field == field_number and wire == 2 and isinstance(payload, bytes):
            return payload
    return None


def note_text(blob: bytes) -> str:
    """The note's plain text, or "" if the expected path is not present."""
    document = _submessage(blob, 2)
    if document is None:
        return ""
    note = _submessage(document, 3)
    if note is None:
        return ""
    text = _submessage(note, 2)
    if text is None:
        return ""
    return text.decode("utf-8", errors="replace")


@dataclass
class BodyFacts:
    """Everything the oracle reads out of one note body."""

    text: str
    anchors: int
    uuids: set[str]
    urls: list[str]
    inline_links: int
    inline_hashtags: int
    inline_mentions: int

    @classmethod
    def empty(cls) -> "BodyFacts":
        """A note with no body row at all, four of which exist in a real account.

        Constructed here rather than positionally at the call site: this
        dataclass has grown twice, and both times a positional call elsewhere
        kept compiling and started raising at runtime instead.
        """
        return cls(
            text="",
            anchors=0,
            uuids=set(),
            urls=[],
            inline_links=0,
            inline_hashtags=0,
            inline_mentions=0,
        )

    @property
    def text_length(self) -> int:
        return len(self.text)

    def as_dict(self) -> dict:
        return {
            "text_length": self.text_length,
            "anchors": self.anchors,
            "referenced_attachments": len(self.uuids),
            "urls": len(self.urls),
            "distinct_urls": len(set(self.urls)),
            "inline_links": self.inline_links,
            "inline_hashtags": self.inline_hashtags,
            "inline_mentions": self.inline_mentions,
        }


def parse(blob: bytes) -> BodyFacts:
    """Read a decompressed body blob. Never raises on malformed input."""
    text = note_text(blob)
    # UUIDs, link targets and inline UTIs live in the attribute records after
    # the text, so they are scanned over the whole blob rather than the text.
    scan = blob.decode("utf-8", errors="replace")
    return BodyFacts(
        text=text,
        anchors=text.count(OBJECT_REPLACEMENT),
        uuids={m.group(0) for m in UUID_RE.finditer(scan)},
        urls=URL_RE.findall(scan),
        inline_links=scan.count(INLINE_LINK),
        inline_hashtags=scan.count(INLINE_HASHTAG),
        inline_mentions=scan.count(INLINE_MENTION),
    )


# ---- attribute runs ---------------------------------------------------
#
# The note's attributed string is a plain text blob plus a list of runs, each
# covering a length of that text. A run carrying field 9 is a hyperlink, and
# field 9 holds the target. Run lengths sum to the text length, so walking them
# gives an exact (offset, length, url) for every link in the note.
#
# This is the only way to recover a note's links. The AppleScript `body`
# property serialises a link as `<u>text</u>` with no href, so a body read
# followed by a body write destroys every link in the note.

RUN_LENGTH_FIELD = 1
RUN_LINK_FIELD = 9
NOTE_TEXT_FIELD = 2
NOTE_RUN_FIELD = 5


@dataclass(frozen=True)
class Link:
    """One hyperlink, located by UTF-16 code unit offset into the note text.

    Offsets are UTF-16 because that is what NSAttributedString counts, and the
    note is one. Slicing a Python string by these numbers is wrong for any note
    containing an astral character. A note holding a few emoji drifts every offset
    past the first one, which made extracted link text start several characters
    late until this was fixed.
    """

    start: int
    length: int
    url: str

    @property
    def end(self) -> int:
        return self.start + self.length

    def text_in(self, text: str) -> str:
        """The text this link covers, sliced correctly in UTF-16 space."""
        units = text.encode("utf-16-le")
        return units[self.start * 2 : self.end * 2].decode(
            "utf-16-le", errors="replace"
        )


def _note_message(blob: bytes) -> bytes | None:
    document = _submessage(blob, 2)
    return _submessage(document, 3) if document is not None else None


# ---- attachment runs --------------------------------------------------
#
# Every attachment in the text, image or inline, is one U+FFFC whose run carries
# field 12: an attachment-info message holding the attachment's identifier (1)
# and its type UTI (2). The identifier is the row's ZIDENTIFIER, so walking the
# runs gives the exact UTF-16 offset of each attachment and which row it is. A
# tag at offset 30 of a hub note reads as
#
#     run length 1, field 12 = {1: "64FE54E2-...", 2: "...inlinetextattachment.hashtag"}
#
# which is the only place a tag's position is recorded. `body of note` renders it
# as a bare `<br>`, the same as a note-link chip.

RUN_ATTACHMENT_FIELD = 12


@dataclass(frozen=True)
class AttachmentRun:
    """One attachment character, located by UTF-16 offset into the note text."""

    start: int
    identifier: str
    uti: str | None


def attachment_runs(blob: bytes) -> list[AttachmentRun]:
    """Every attachment character in the note, in document order."""
    note = _note_message(blob)
    if note is None:
        return []

    found: list[AttachmentRun] = []
    offset = 0
    for field, wire, payload in _walk(note):
        if field != NOTE_RUN_FIELD or wire != 2 or not isinstance(payload, bytes):
            continue
        length = 0
        info: bytes | None = None
        for sub_field, sub_wire, sub_payload in _walk(payload):
            if sub_field == RUN_LENGTH_FIELD and sub_wire == 0:
                length = int(sub_payload)
            elif (
                sub_field == RUN_ATTACHMENT_FIELD
                and sub_wire == 2
                and isinstance(sub_payload, bytes)
            ):
                info = sub_payload
        if info is not None:
            identifier = uti = None
            for f, w, p in _walk(info):
                if w != 2 or not isinstance(p, bytes):
                    continue
                if f == 1:
                    identifier = p.decode("utf-8", errors="replace")
                elif f == 2:
                    uti = p.decode("utf-8", errors="replace")
            if identifier:
                found.append(
                    AttachmentRun(start=offset, identifier=identifier, uti=uti)
                )
        offset += length
    return found


def links(blob: bytes) -> list[Link]:
    """Every hyperlink in the note, in document order.

    Offsets are UTF-16 code units, matching NSAttributedString. Use
    `Link.text_in` to slice rather than indexing the string directly.
    """
    note = _note_message(blob)
    if note is None:
        return []

    found: list[Link] = []
    offset = 0
    for field, wire, payload in _walk(note):
        if field != NOTE_RUN_FIELD or wire != 2 or not isinstance(payload, bytes):
            continue
        length = 0
        url: str | None = None
        for sub_field, sub_wire, sub_payload in _walk(payload):
            if sub_field == RUN_LENGTH_FIELD and sub_wire == 0:
                length = int(sub_payload)
            elif (
                sub_field == RUN_LINK_FIELD
                and sub_wire == 2
                and isinstance(sub_payload, bytes)
            ):
                url = sub_payload.decode("utf-8", errors="replace")
        if url:
            found.append(Link(start=offset, length=length, url=url))
        offset += length
    return found


# ---- paragraph styles -------------------------------------------------
#
# Each attribute run carries its paragraph's style as field 2: the style type
# (field 1: heading, list, checklist and so on), alignment (2), writing
# direction (3), indent (4), for a checklist item its todo identity and done
# state (5), hints (6) and the paragraph's identity (9). Notes gives every
# character one (TTStyle in the text storage), so comparing the raw bytes
# character by character says whether a write left a paragraph's style alone.

RUN_PARAGRAPH_STYLE_FIELD = 2


def paragraph_styles(blob: bytes) -> list[bytes]:
    """The raw paragraph style of each UTF-16 unit of the note's text."""
    note = _note_message(blob)
    if note is None:
        return []
    out: list[bytes] = []
    for field, wire, payload in _walk(note):
        if field != NOTE_RUN_FIELD or wire != 2 or not isinstance(payload, bytes):
            continue
        length = 0
        style = b""
        for sub_field, sub_wire, sub_payload in _walk(payload):
            if sub_field == RUN_LENGTH_FIELD and sub_wire == 0:
                length = int(sub_payload)
            elif (
                sub_field == RUN_PARAGRAPH_STYLE_FIELD
                and sub_wire == 2
                and isinstance(sub_payload, bytes)
            ):
                style = sub_payload
        out.extend([style] * length)
    return out


#: A run's own font (field 3): name (1), size (2) and weight. Left out for text
#: typed in Notes, which then takes its size from the paragraph's style.
RUN_FONT_FIELD = 3


def font_runs(blob: bytes) -> list[bytes]:
    """The raw font of every run that carries one, in document order. Empty for
    a note whose text all shows at Notes' own sizes."""
    note = _note_message(blob)
    if note is None:
        return []
    return [
        sub_payload
        for field, wire, payload in _walk(note)
        if field == NOTE_RUN_FIELD and wire == 2 and isinstance(payload, bytes)
        for sub_field, sub_wire, sub_payload in _walk(payload)
        if sub_field == RUN_FONT_FIELD and sub_wire == 2 and isinstance(sub_payload, bytes)
    ]


STYLE_TYPE_FIELD = 1
STYLE_TODO_FIELD = 5
TODO_DONE_FIELD = 2
#: The style type of a checklist item.
CHECKLIST_STYLE = 103


def checklist_state(style: bytes) -> bool | None:
    """For a checklist item's paragraph style, whether it is ticked; None for
    any other paragraph."""
    kind = 3
    done: bool | None = None
    if not style:
        return None
    for field, wire, payload in _walk(style):
        if field == STYLE_TYPE_FIELD and wire == 0:
            kind = int(payload)
        elif field == STYLE_TODO_FIELD and wire == 2 and isinstance(payload, bytes):
            done = False
            for sub_field, sub_wire, sub_payload in _walk(payload):
                if sub_field == TODO_DONE_FIELD and sub_wire == 0:
                    done = bool(sub_payload)
    if kind != CHECKLIST_STYLE:
        return None
    return bool(done)


def without_done(style: bytes) -> bytes:
    """The style with a checklist item's done state left out, to compare what
    else a write kept."""
    if checklist_state(style) is None:
        return style
    out = bytearray()
    for field, wire, payload in _walk(style):
        if field == STYLE_TODO_FIELD and wire == 2 and isinstance(payload, bytes):
            inner = bytearray()
            for sub_field, sub_wire, sub_payload in _walk(payload):
                if sub_field == TODO_DONE_FIELD:
                    continue
                inner += _encode_field(sub_field, sub_wire, sub_payload)
            out += _encode_field(field, wire, bytes(inner))
        else:
            out += _encode_field(field, wire, payload)
    return bytes(out)


#: A paragraph style's own identity (field 9), a 16-byte UUID.
STYLE_UUID_FIELD = 9


def paragraph_uuid(style: bytes) -> bytes | None:
    """A paragraph style's identity, which Notes often shares across
    consecutive paragraphs of one style."""
    for field, wire, payload in _walk(style or b""):
        if field == STYLE_UUID_FIELD and wire == 2 and isinstance(payload, bytes):
            return payload
    return None


def without_uuid(style: bytes) -> bytes:
    """The style with its paragraph identity left out."""
    out = bytearray()
    for field, wire, payload in _walk(style or b""):
        if field != STYLE_UUID_FIELD:
            out += _encode_field(field, wire, payload)
    return bytes(out)


#: A paragraph's writing direction (field 3), stored as NSWritingDirection + 1:
#: left out for natural, 1 for left to right, 2 for right to left. Found by
#: archiving ICTTParagraphStyle with each property set.
STYLE_DIRECTION_FIELD = 3


def writing_direction(style: bytes) -> int | None:
    """The stored writing direction, or None when it is natural (left out)."""
    for field, wire, payload in _walk(style or b""):
        if field == STYLE_DIRECTION_FIELD and wire == 0:
            return payload
    return None


def without_direction(style: bytes) -> bytes:
    """The style with its writing direction left out."""
    out = bytearray()
    for field, wire, payload in _walk(style or b""):
        if field != STYLE_DIRECTION_FIELD:
            out += _encode_field(field, wire, payload)
    return bytes(out)


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _encode_field(field: int, wire: int, payload) -> bytes:
    key = _encode_varint((field << 3) | wire)
    if wire == 0:
        return key + _encode_varint(int(payload))
    if wire == 2:
        return key + _encode_varint(len(payload)) + bytes(payload)
    if wire == 5:
        return key + (payload if isinstance(payload, bytes) else int(payload).to_bytes(4, "little"))
    if wire == 1:
        return key + (payload if isinstance(payload, bytes) else int(payload).to_bytes(8, "little"))
    raise ValueError(f"wire type {wire}")


# ---- the replica table ------------------------------------------------
#
# The native path depends on it. The note message holds, besides the text and
# runs:
#
#     3  Substring, repeated: 1 CharID {1 replica index, 2 clock}, 2 length, ...
#     4  VectorTimestamp: 1 Clock, repeated: 1 replica UUID (16 bytes),
#        2 ReplicaClock, repeated: {1 clock}. The first is text, the second style.
#
# Replica index N in a CharID is the Nth clock in the vector, 1-based; 0 is the
# sentinel the start and end substrings use. A substring of length L starting at
# clock C owns the character IDs C .. C+L-1 for its replica.
#
# The invariant a writer keeps: no two substrings of one replica claim the same
# character ID, and each replica's text clock is past every ID it has issued. A
# writer that reuses a replica ID without resuming its clock breaks the first.


def _fields(buf: bytes) -> dict[int, list]:
    out: dict[int, list] = {}
    for field, _wire, payload in _walk(buf):
        out.setdefault(field, []).append(payload)
    return out


def replica_table(blob: bytes) -> list[tuple[str, list[int]]]:
    """[(replica UUID, [text clock, style clock])] in vector order."""
    import uuid as uuid_module

    note = _note_message(blob)
    vector = _submessage(note, 4) if note is not None else None
    if vector is None:
        return []
    table = []
    for clock in _fields(vector).get(1, []):
        f = _fields(clock)
        if not f.get(1) or not isinstance(f[1][0], bytes) or len(f[1][0]) != 16:
            continue
        ticks = [_fields(rc).get(1, [0])[0] for rc in f.get(2, [])]
        table.append((str(uuid_module.UUID(bytes=f[1][0])).upper(), ticks))
    return table


def replica_clock(blob: bytes, replica: str) -> int | None:
    """The text clock the note holds for one replica, or None if it has none."""
    for rid, ticks in replica_table(blob):
        if rid == replica.upper():
            return ticks[0] if ticks else 0
    return None


def replica_violations(blob: bytes) -> list[str]:
    """Every break of the invariant, as a sentence. Empty means it holds."""
    note = _note_message(blob)
    if note is None:
        return []
    table = replica_table(blob)
    claimed: dict[int, list[tuple[int, int]]] = {}
    for sub in _fields(note).get(3, []):
        if not isinstance(sub, bytes):
            continue
        f = _fields(sub)
        if not f.get(1) or not isinstance(f[1][0], bytes):
            continue
        cid = _fields(f[1][0])
        replica, start = cid.get(1, [0])[0], cid.get(2, [0])[0]
        length = f.get(2, [0])[0]
        if replica and length:
            claimed.setdefault(replica, []).append((start, start + length))
    problems = []
    for replica, spans in claimed.items():
        if replica > len(table):
            problems.append(f"replica index {replica} has no clock in the vector")
            continue
        spans.sort()
        for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
            if b0 < a1:
                problems.append(
                    f"replica {replica}: IDs {b0}..{min(a1, b1) - 1} claimed twice"
                )
        if table[replica - 1][1] and table[replica - 1][1][0] < spans[-1][1]:
            problems.append(
                f"replica {replica}: vector clock {table[replica - 1][1][0]} "
                f"is behind issued ID {spans[-1][1] - 1}"
            )
    return problems


# ---- an attachment's View As size ---------------------------------------

#: `preferredViewSize` as NotesShared numbers it, titled the way NotesUI's size
#: menu titles it.
VIEW_SIZES = {0: "large", 1: "small", 2: "medium"}
DEFAULT_VIEW_SIZE = "large"

#: ZATTACHMENTVIEWTYPE on the note row, which View > Attachment View > Set All
#: sets. An attachment with no size of its own displays at it.
NOTE_VIEW_TYPES = {0: "large", 1: "small"}


def view_size(register: bytes | None) -> str | None:
    """The View As size an attachment's ZMERGEABLEPREFERREDVIEWSIZE holds.

    The register is a last-writer-wins pair: field 1 a timestamp (a double),
    field 2 a message whose field 1 is the size as a zigzag-encoded `sint32`.
    Stored 2 is therefore 1, Small, though the bytes read as if 2 were Medium;
    NotesShared's own getter settled it.

    None when the attachment has no size of its own: it then displays at its
    note's setting (`note_view_size`), and Set All erases every attachment's own
    size in the note. Stored 0 is an explicit Large, which a note set to
    Small does not override. A value Notes does not title comes back as
    `size N`, so it is never mistaken for a known size.
    """
    if not register:
        return None
    inner = _submessage(register, 2)
    if inner is None:
        return None
    for field_number, wire, payload in _walk(inner):
        if field_number == 1 and wire == 0 and isinstance(payload, int):
            value = (payload >> 1) ^ -(payload & 1)
            return VIEW_SIZES.get(value, f"size {value}")
    return VIEW_SIZES[0]


def note_view_size(view_type: int | None) -> str:
    """The size a note's attachments display at when they have none of their own."""
    if not view_type:
        return DEFAULT_VIEW_SIZE
    return NOTE_VIEW_TYPES.get(view_type, f"size {view_type}")
