"""Split a note body into an editable working set, and put it back together.

The whole point: never hand a whole note body to anything that edits it. A note
with a handful of photographs in it runs to megabytes, almost all of which is
base64 image data sitting inline in `src` attributes. Editing the text means
touching a few tens of kilobytes, so the images should not be in the room.

    DIR/
      body.html          every image replaced by <img data-notekit="NN">
      media/NN.ext       the real bytes
      media/NN.b64       only when re-encoding would not be byte-exact
      attachments.json   the inventory, including what the body cannot express

Recomposition has to be exact, so the tag is stored as a template with the base64
payload replaced by a marker, and the payload is rebuilt from the media file. That
keeps the inventory small: storing the tag verbatim instead makes attachments.json
as large as the note itself and gains nothing.

Base64 re-encoding is only byte-exact if the original was canonical, which Notes
emits but nothing guarantees. So decompose checks, and when a payload would not
survive the round trip it is kept verbatim in a sidecar. A round trip with no edit
is then byte-identical by construction, which the tests assert over every file in
the test corpus.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# Notes writes hrefs unquoted, so any parser has to accept three quoting forms.
# All 71 anchors in the RESTORE-1 corpus file are unquoted.
ANCHOR = re.compile(
    r"""<a\s+[^>]*href=(?:"([^"]*)"|'([^']*)'|([^\s>]+))[^>]*>""",
    re.IGNORECASE,
)

DATA_IMG = re.compile(
    r"""<img\b[^>]*\bsrc="data:image/(?P<mime>[^;"]+);base64,(?P<b64>[^"]+)"[^>]*>""",
    re.IGNORECASE,
)

# An image's View As size can ride on its placeholder, `data-notekit-size`, which
# `read` writes and an edit reads (notekit.sizes). Recomposing drops it.
PLACEHOLDER = re.compile(r'<img data-notekit="(\d+)"(?:\s+data-notekit-size="[^"]*")?\s*/?>')

PAYLOAD_MARKER = "\x00NOTEKIT_B64\x00"

MIME_EXT = {
    "jpeg": "jpg",
    "jpg": "jpg",
    "png": "png",
    "gif": "gif",
    "heic": "heic",
    "heif": "heif",
    "tiff": "tiff",
    "webp": "webp",
    "svg+xml": "svg",
    "bmp": "bmp",
}


@dataclass
class Media:
    """One inline image lifted out of the body."""

    index: int
    mime: str
    filename: str
    tag_template: str
    byte_length: int = 0
    decoded: bool = True
    exact_reencode: bool = True

    #: The original base64 text. Held in memory for round trips, never written
    #: to attachments.json, because that is what made the inventory 3.6 MB.
    payload: str = field(default="", repr=False, compare=False)

    def to_json(self) -> dict:
        return {
            "index": self.index,
            "mime": self.mime,
            "filename": self.filename,
            "tag_template": self.tag_template,
            "byte_length": self.byte_length,
            "decoded": self.decoded,
            "exact_reencode": self.exact_reencode,
        }

    @property
    def sidecar(self) -> str:
        return f"{self.index:02d}.b64"

    def tag(self, payload: str) -> str:
        return self.tag_template.replace(PAYLOAD_MARKER, payload)


@dataclass
class Decomposed:
    body: str
    media: list[Media] = field(default_factory=list)

    @property
    def inline_bytes_removed(self) -> int:
        return sum(m.byte_length for m in self.media)


def decompose(html: str, media_dir: Path | None = None) -> Decomposed:
    """Replace inline base64 images with placeholders, writing bytes to disk."""
    media: list[Media] = []

    def swap(match: re.Match) -> str:
        index = len(media)
        mime = match.group("mime").lower()
        payload = match.group("b64")
        ext = MIME_EXT.get(mime, re.sub(r"[^a-z0-9]", "", mime) or "bin")
        name = f"{index:02d}.{ext}"

        raw = b""
        decoded = True
        try:
            raw = base64.b64decode(payload, validate=False)
        except (binascii.Error, ValueError):
            decoded = False

        exact = decoded and base64.b64encode(raw).decode("ascii") == payload

        item = Media(
            index=index,
            mime=mime,
            filename=name,
            tag_template=match.group(0).replace(payload, PAYLOAD_MARKER),
            byte_length=len(raw),
            decoded=decoded,
            exact_reencode=exact,
            payload=payload,
        )

        if media_dir is not None:
            media_dir.mkdir(parents=True, exist_ok=True)
            if decoded:
                (media_dir / name).write_bytes(raw)
            if not exact:
                # Keep the original text so the round trip stays byte-exact even
                # when the payload is not canonical base64.
                (media_dir / item.sidecar).write_text(payload, encoding="ascii")

        media.append(item)
        return f'<img data-notekit="{index}">'

    return Decomposed(body=DATA_IMG.sub(swap, html), media=media)


def recompose(body: str, media: list[Media], media_dir: Path | None = None) -> str:
    """Inverse of decompose. Restores each original tag byte for byte."""
    by_index = {m.index: m for m in media}

    def payload_for(item: Media) -> str:
        if item.payload:
            return item.payload
        if media_dir is None:
            raise ValueError(
                f"media {item.index} has no payload in memory and no media "
                f"directory was given to read it back from"
            )
        if not item.exact_reencode or not item.decoded:
            return (media_dir / item.sidecar).read_text(encoding="ascii")
        return base64.b64encode((media_dir / item.filename).read_bytes()).decode(
            "ascii"
        )

    def swap(match: re.Match) -> str:
        index = int(match.group(1))
        item = by_index.get(index)
        if item is None:
            raise KeyError(
                f"body references media {index} but attachments.json has no "
                f"such entry. Recomposing would drop an image."
            )
        return item.tag(payload_for(item))

    return PLACEHOLDER.sub(swap, body)


def links(html: str) -> list[str]:
    """Every href in the body, in document order, any quoting form."""
    return [
        next(g for g in m.groups() if g is not None) for m in ANCHOR.finditer(html)
    ]


def write_working_set(
    out_dir: Path, html: str, meta: dict, inventory: list[dict]
) -> Decomposed:
    out_dir.mkdir(parents=True, exist_ok=True)
    result = decompose(html, out_dir / "media")
    (out_dir / "body.html").write_text(result.body, encoding="utf-8")
    (out_dir / "attachments.json").write_text(
        json.dumps(
            {"media": [m.to_json() for m in result.media], "inventory": inventory},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (out_dir / "meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return result


def read_working_set(in_dir: Path) -> str:
    """Recompose a working set back into a full body."""
    body = (in_dir / "body.html").read_text(encoding="utf-8")
    payload = json.loads((in_dir / "attachments.json").read_text(encoding="utf-8"))
    media = [Media(**m) for m in payload["media"]]
    return recompose(body, media, in_dir / "media")
