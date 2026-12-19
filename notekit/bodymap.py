"""Find where each attachment character of the note text sits in the body HTML.

`body of note` renders an inline attachment, a tag or a note-link chip, as a bare
`<br>`, which is also how it renders an empty line. So nothing in the HTML says
which `<br>` was a tag. The note text does: every attachment is one U+FFFC whose
attribute run names the attachment. This module lines the two up so a tag's `<br>`
can be replaced by a placeholder a working set can carry.

**Why line by line, and why exactly.** Text matching, which is how links are put
back (`reconstruct.py`), cannot work here: a chip and a tag render identically, so
an ordered search for "a line holding one `<br>`" finds the chip as readily as the
tag, and a placeholder on the wrong `<br>` turns a note-link into a tag. Instead
both sides are reduced to one symbol sequence per line:

  * the text: each character, with each attachment as the HTML renders it:
    an image or a table as OBJ, a link preview as the characters of its URL,
    and everything else as BR. That last group is wider than tags and chips:
    a PDF or a Markdown file attached to a note also comes back as a bare
    `<br>`, measured on two real notes that failed to align until it was
    counted;
  * the HTML: each character of text, `<br>` as BR, `<img>` and `<object>...`
    as OBJ, and a line ending wherever a block closes.

Notes writes an empty line as `<div><br></div>`, and a line holding only an
inline attachment as `<div><br><br></div>`, so a body line may carry one
trailing BR more than its text line. Beyond that the lines must match symbol for
symbol and the line counts must agree, or nothing is placed. The k-th BR of a
line is then the k-th inline attachment of the same line, with no guessing
involved, and a body that does not line up is reported as such rather than
approximated.
"""

from __future__ import annotations

import html as html_module
import re
from dataclasses import dataclass, field

from .db import IMAGE_UTIS, TABLE_UTI, URL_UTI
from .protobuf import OBJECT_REPLACEMENT, AttachmentRun

INLINE_PREFIX = "com.apple.notes.inlinetextattachment."
LINE_SEPARATOR = chr(0x2028)

TOKEN = re.compile(r"<!--.*?-->|<[^>]*>|[^<]+", re.DOTALL)
TAG_NAME = re.compile(r"<\s*(/?)\s*([a-zA-Z0-9]+)")

#: Elements that end a line when they close.
BLOCKS = {
    "div", "p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote",
    "ul", "ol", "dl", "dt", "dd",
}

BR = "\x00BR"
OBJ = "\x00OBJ"


@dataclass(frozen=True)
class Sym:
    """One symbol of a line: a character, BR or OBJ, and where it came from."""

    kind: str
    #: For the HTML side, the span of source the symbol came from. For the text
    #: side, the UTF-16 offset of the character.
    start: int
    end: int = 0
    identifier: str | None = None


@dataclass
class Alignment:
    #: identifier -> (start, end) of the `<br>` in the HTML that renders it.
    spans: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: Why the body could not be aligned, or None when it was.
    failure: str | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None


def html_lines(body: str) -> list[list[Sym]]:
    """The body as lines of symbols, with source spans."""
    lines: list[list[Sym]] = []
    line: list[Sym] = []
    depth = 0
    skip_until: str | None = None
    skip_start = 0

    def end_line():
        nonlocal line
        if line:
            lines.append(line)
            line = []

    for m in TOKEN.finditer(body):
        token = m.group(0)
        if token.startswith("<!--"):
            continue
        if token.startswith("<"):
            tm = TAG_NAME.match(token)
            if not tm:
                continue
            closing, name = tm.group(1) == "/", tm.group(2).lower()
            if skip_until is not None:
                if closing and name == skip_until:
                    line.append(Sym(OBJ, skip_start, m.end()))
                    skip_until = None
                continue
            if name == "br":
                line.append(Sym(BR, m.start(), m.end()))
            elif name == "img":
                line.append(Sym(OBJ, m.start(), m.end()))
            elif name in ("object", "table") and not closing:
                skip_until, skip_start = name, m.start()
            elif name in BLOCKS:
                if closing:
                    depth = max(0, depth - 1)
                else:
                    depth += 1
                # A line ends where a block closes, and where a new block opens
                # inside a line that already has content, which is how a
                # nested list item starts.
                end_line()
            continue
        if skip_until is not None:
            continue
        # A newline in this HTML is never content, because every line of the
        # note is its own block. Notes puts one after each block in the source,
        # and between `<ol>` and its first `<li>`, where counting it made a list
        # read as twice as many lines as the text holds.
        text = html_module.unescape(token).replace("\n", "")
        if depth == 0 and not text.strip():
            continue  # source formatting between blocks
        for ch in text:
            if ch != LINE_SEPARATOR:  # see text_lines
                line.append(Sym(_norm(ch), m.start(), m.end()))
    end_line()
    return lines


def text_lines(
    text: str, runs: list[AttachmentRun], urls: dict[str, str] | None = None
) -> list[list[Sym]]:
    """The note text as lines of symbols, attachments resolved through runs.

    `urls` maps a link preview's identifier to its URL, which is what the body
    shows in its place. Without it a preview counts as OBJ and its line will not
    align, which is the safe direction.
    """
    urls = urls or {}
    by_offset = {r.start: r for r in runs}
    lines: list[list[Sym]] = [[]]
    unit = 0
    for ch in text:
        if ch == "\n":
            lines.append([])
        elif ch == OBJECT_REPLACEMENT:
            run = by_offset.get(unit)
            uti = run.uti if run else None
            identifier = run.identifier if run else None
            if run is None:
                # A stray U+FFFC with no attachment behind it. Measured on a
                # real note: the body renders it as nothing at all.
                pass
            elif uti in IMAGE_UTIS or uti == TABLE_UTI:
                lines[-1].append(Sym(OBJ, unit, identifier=identifier))
            elif uti == URL_UTI:
                url = urls.get(identifier or "")
                if url:
                    lines[-1].extend(Sym(_norm(c), unit) for c in url)
                else:
                    lines[-1].append(Sym(OBJ, unit, identifier=identifier))
            else:
                lines[-1].append(Sym(BR, unit, identifier=identifier))
        elif ch == LINE_SEPARATOR:
            pass  # see _norm_line
        else:
            lines[-1].append(Sym(_norm(ch), unit))
        unit += 2 if ord(ch) > 0xFFFF else 1
    return lines


# A U+2028 line separator is left out on both sides. The body sometimes keeps it
# as a literal character and sometimes drops it altogether, at a link or bold
# boundary, measured on four real notes. It is never an attachment, so ignoring
# it costs the alignment nothing.


def _norm(ch: str) -> str:
    return " " if ch == "\xa0" else ch


def _kinds(line: list[Sym]) -> list[str]:
    return [s.kind for s in line]


def align(
    body: str,
    text: str,
    runs: list[AttachmentRun],
    urls: dict[str, str] | None = None,
) -> Alignment:
    """Map each attachment character that renders as `<br>` onto that `<br>`."""
    hl = html_lines(body)
    tl = text_lines(text, runs, urls)
    # A note ending in a newline has an empty last text line with no block.
    while tl and not tl[-1] and len(tl) > len(hl):
        tl.pop()
    if len(hl) != len(tl):
        return Alignment(
            failure=f"the body has {len(hl)} line(s) and the text {len(tl)}"
        )

    out = Alignment()
    for number, (h, t) in enumerate(zip(hl, tl), start=1):
        hk, tk = _kinds(h), _kinds(t)
        if hk == tk:
            pass
        elif hk == tk + [BR]:
            h = h[:-1]
        else:
            shown = "".join("<br>" if k == BR else "[obj]" if k == OBJ else k for k in tk)
            return Alignment(
                failure=f"line {number} does not match the text: {shown[:60]!r}"
            )
        for hs, ts in zip(h, t):
            if ts.kind == BR and ts.identifier:
                out.spans[ts.identifier] = (hs.start, hs.end)
    return out
