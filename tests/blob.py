"""Build a note body blob in the shape Notes stores, for tests that need no Notes.

Only what `protobuf` reads: Document(2) -> Note(3) -> text(2), followed by one
attribute run (5) per segment. An attachment segment is a single U+FFFC whose run
carries field 12, {1: identifier, 2: uti}, which is how a tag, a note-link chip or
an image is anchored in a real note.
"""

from __future__ import annotations

from dataclasses import dataclass

from notekit.db import INLINE_HASHTAG, INLINE_LINK, Attachment
from notekit.protobuf import OBJECT_REPLACEMENT


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _bytes_field(number: int, payload: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def _varint_field(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


@dataclass(frozen=True)
class Att:
    """An attachment character in a test note."""

    identifier: str
    uti: str


def tag(identifier: str) -> Att:
    return Att(identifier, INLINE_HASHTAG)


def chip(identifier: str) -> Att:
    return Att(identifier, INLINE_LINK)


def body_blob(*segments: str | Att) -> bytes:
    text = ""
    runs = b""
    for seg in segments:
        if isinstance(seg, str):
            if not seg:
                continue
            text += seg
            units = len(seg.encode("utf-16-le")) // 2
            runs += _bytes_field(5, _varint_field(1, units))
        else:
            text += OBJECT_REPLACEMENT
            info = _bytes_field(1, seg.identifier.encode()) + _bytes_field(
                2, seg.uti.encode()
            )
            runs += _bytes_field(5, _varint_field(1, 1) + _bytes_field(12, info))
    note = _bytes_field(2, text.encode("utf-8")) + runs
    return _bytes_field(2, _bytes_field(3, note))


def tag_row(pk: int, note_pk: int, identifier: str, name: str) -> Attachment:
    return Attachment(
        pk=pk,
        note_pk=note_pk,
        uti=None,
        inline_uti=INLINE_HASHTAG,
        title=None,
        url=None,
        filename=None,
        identifier=identifier,
        alt_text=name,
        token=name.lstrip("#").upper(),
    )


def chip_row(pk: int, note_pk: int, identifier: str, target: str) -> Attachment:
    return Attachment(
        pk=pk,
        note_pk=note_pk,
        uti=None,
        inline_uti=INLINE_LINK,
        title=None,
        url=None,
        filename=None,
        identifier=identifier,
        alt_text="Target",
        token=f"applenotes:note/{target.lower()}",
    )


def image(identifier: str, uti: str = "public.png") -> Att:
    return Att(identifier, uti)


def image_row(pk: int, note_pk: int, identifier: str, view_size: str | None = None,
              uti: str = "public.png") -> Attachment:
    """An image row. `view_size` is its own size; None takes the note's setting."""
    return Attachment(
        pk=pk,
        note_pk=note_pk,
        uti=uti,
        inline_uti=None,
        title=None,
        url=None,
        filename="image.png",
        identifier=identifier,
        view_size=view_size,
    )


def view_size_register(stored: int, timestamp: float = 785_000_000.0) -> bytes:
    """ZMERGEABLEPREFERREDVIEWSIZE as Notes writes it, with the stored varint.

    Stored is the zigzag form: 2 for Small, 4 for Medium.
    """
    import struct

    return (_varint(1 << 3 | 1) + struct.pack("<d", timestamp)
            + _bytes_field(2, _varint_field(1, stored)))


def crdt_blob(text: str, substrings: list[tuple[int, int, int]], vector: list[tuple[str, int]]) -> bytes:
    """A body with a replica table, for the native path's checks.

    `substrings` is [(replica index, start clock, length)], 1-based as Notes
    stores it. `vector` is [(replica UUID, text clock)] in vector order.
    """
    import uuid as uuid_module

    note = _bytes_field(2, text.encode("utf-8"))
    for replica, start, length in substrings:
        char_id = _varint_field(1, replica) + _varint_field(2, start)
        note += _bytes_field(3, _bytes_field(1, char_id) + _varint_field(2, length))
    clocks = b""
    for rid, clock in vector:
        clocks += _bytes_field(
            1,
            _bytes_field(1, uuid_module.UUID(rid).bytes)
            + _bytes_field(2, _varint_field(1, clock))
            + _bytes_field(2, _varint_field(1, 0)),
        )
    note += _bytes_field(4, clocks)
    return _bytes_field(2, _bytes_field(3, note))
