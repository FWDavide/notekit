"""Rebuild a note body with the links the read channel dropped.

The problem, in one sentence: `body of note` returns a stored link as
`<u>text</u>` with no href, so writing that body back deletes every link in the
note while leaving the text byte-identical.

The database holds every link as an exact (offset, length, url) triple against
the note's plain text, so the anchors can be put back before the write.

**Why this matches on text rather than on offsets.** The first attempt mapped
database offsets onto the body HTML by counting which tags consume a character.
It does not work: `<div><b><h1>x</h1></b></div>` closes three tags for one
newline, the literal newlines between lines in the HTML are themselves text, and
offsets are UTF-16 code units so astral emoji shift everything after them. That
version placed a fifth of a link-heavy note's links and put one of them on the
wrong words, which is worse than placing none.

Ordered text matching has none of those failure modes. Links come out of the
database in document order and the body HTML is in the same order, so a forward
scan with a moving cursor finds each one. Most links cover text that is exactly
their own URL, which makes the search string unambiguous.
"""

from __future__ import annotations

import html as html_module
import re
from dataclasses import dataclass

from .protobuf import Link

#: Spans already inside an anchor, which must not be wrapped again.
EXISTING_ANCHOR = re.compile(r"<a\b[^>]*>.*?</a>", re.IGNORECASE | re.DOTALL)
TAG_SPAN = re.compile(r"<[^>]*>")


@dataclass
class Restoration:
    body: str
    placed: int
    already_linked: int
    missed: list[Link]

    @property
    def total(self) -> int:
        return self.placed + self.already_linked + len(self.missed)

    def summary(self) -> str:
        return (
            f"{self.placed} restored, {self.already_linked} already anchored, "
            f"{len(self.missed)} not located"
        )


def _blocked_spans(body: str) -> list[tuple[int, int]]:
    """Regions the search must not match inside: tags and existing anchors."""
    spans = [(m.start(), m.end()) for m in EXISTING_ANCHOR.finditer(body)]
    spans += [(m.start(), m.end()) for m in TAG_SPAN.finditer(body)]
    return sorted(spans)


def _blocked(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(s < end and e > start for s, e in spans)


def restore_links(body: str, links: list[Link], text: str) -> Restoration:
    """Wrap the text each link covers in a real anchor.

    A link that cannot be located is reported rather than dropped silently,
    because dropping it is precisely the failure this exists to prevent.
    """
    if not links:
        return Restoration(body=body, placed=0, already_linked=0, missed=[])

    spans = _blocked_spans(body)
    anchored = [(m.start(), m.end()) for m in EXISTING_ANCHOR.finditer(body)]

    edits: list[tuple[int, int, str]] = []
    missed: list[Link] = []
    already = 0
    cursor = 0

    for link in links:
        needle = link.text_in(text).strip()
        if not needle:
            missed.append(link)
            continue

        # The body escapes what the plain text does not, and it escapes badly:
        # the read channel emits `&amp` with no semicolon, so a URL carrying a
        # query string never matches either the raw or the properly escaped
        # form, which any note holding query-string URLs hits. Notes parses
        # the broken form back to `&` on write, verified stable over two further
        # cycles, so matching it is safe.
        escaped = html_module.escape(needle, quote=False)
        candidates = [
            escaped,
            needle,
            needle.replace("&", "&amp"),
            escaped.replace("&amp;", "&amp"),
        ]
        seen_candidates: list[str] = []
        for candidate in candidates:
            if candidate not in seen_candidates:
                seen_candidates.append(candidate)
        candidates = seen_candidates

        found = -1
        for candidate in candidates:
            at = body.find(candidate, cursor)
            while at != -1 and _blocked(spans, at, at + len(candidate)):
                if any(s <= at < e for s, e in anchored):
                    break  # already a live anchor, leave it alone
                at = body.find(candidate, at + 1)
            if at != -1:
                if any(s <= at < e for s, e in anchored):
                    already += 1
                    cursor = at + len(candidate)
                    found = -2
                    break
                found = at
                needle = candidate
                break

        if found == -2:
            continue
        if found < 0:
            missed.append(link)
            continue

        edits.append((found, found + len(needle), link.url))
        cursor = found + len(needle)

    rebuilt = body
    placed = 0
    for start, end, url in sorted(edits, key=lambda e: e[0], reverse=True):
        inner = rebuilt[start:end]
        href = html_module.escape(url, quote=True)
        rebuilt = f'{rebuilt[:start]}<a href="{href}">{inner}</a>{rebuilt[end:]}'
        placed += 1

    return Restoration(
        body=rebuilt, placed=placed, already_linked=already, missed=missed
    )


# ---- runs of spaces ---------------------------------------------------
#
# Both write paths collapse a run of spaces to one, the way HTML does, while the
# read channel returns the run as literal spaces. Measured: `set body` of
# `<div>two  spaces</div>` stored "two spaces", and AppKit's conversion for the
# paste path did the same. So a no-op edit of a note holding "Type: #hub  "
# stored "Type: #hub " and nothing reported it, because no check compares a
# no-op's text with what the note held before. 19 notes in the account this was
# measured on hold such a run, and 3 tags are followed by one.
#
# Wrapping the run in `white-space: pre-wrap` keeps it on both paths, as plain
# spaces: measured exact for a run inside a line and for one at a line's end.
# `&nbsp;` was tried too and lost a space in AppKit.

_RUN_OF_SPACES = re.compile(r" {2,}")
_TOKEN = re.compile(r"<!--.*?-->|<[^>]*>|[^<]+", re.DOTALL)
_TAG = re.compile(r"<\s*(/?)\s*([a-zA-Z0-9]+)")
_BLOCKS = {
    "div", "p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote",
    "ul", "ol", "dl", "dt", "dd", "td", "th",
}
PRE_WRAP = '<span style="white-space: pre-wrap">'


def keep_space_runs(body: str) -> str:
    """Wrap each run of two or more spaces inside a line so a write keeps it.

    Only text inside a block is touched. Spaces between blocks are source
    formatting, and wrapping them would make a span outside any line, which a
    write turns into a line of its own. Markup and attribute values are never
    touched, because only text tokens are.

    A run can also straddle markup. Notes wrote a tag's two neighbouring spaces
    as `<span>plain </span><span> line</span>`, one space in each, and once the
    tag between them was deleted they collapsed into one, measured on a live
    native edit. So a space ending one piece of text and a space starting the
    next, with only inline markup between them, are wrapped as well. A `<br>`,
    an `<img>` or a block between them ends the run.
    """
    out: list[str] = []
    depth = 0
    #: Index in `out` of the last text token in this line, while nothing but
    #: inline markup has followed it, and whether it ended in a space.
    last: int | None = None
    last_space = False
    #: Inside a span this already wrapped, so a second pass changes nothing:
    #: every body write calls this, and a tagged write calls it twice.
    in_pre = False
    for m in _TOKEN.finditer(body):
        token = m.group(0)
        if token == PRE_WRAP:
            in_pre = True
            out.append(token)
            continue
        if in_pre:
            if token.lower().startswith("</span"):
                in_pre = False
            out.append(token)
            last = None
            continue
        if token.startswith("<"):
            tm = _TAG.match(token)
            name = tm.group(2).lower() if tm else ""
            if name in _BLOCKS:
                depth = depth - 1 if tm.group(1) else depth + 1
                depth = max(depth, 0)
                last = None
            elif name in ("br", "img", "object", "table", "hr"):
                last = None
            out.append(token)
            continue
        if depth <= 0:
            out.append(token)
            continue
        wrapped = _RUN_OF_SPACES.sub(lambda r: f"{PRE_WRAP}{r.group(0)}</span>", token)
        leading = len(token) - len(token.lstrip(" "))
        if leading and last is not None and last_space:
            if leading == 1 and not wrapped.startswith(PRE_WRAP):
                wrapped = f"{PRE_WRAP} </span>{wrapped[1:]}"
            prev = out[last]
            if not prev.endswith("</span>"):
                trailing = len(prev) - len(prev.rstrip(" "))
                out[last] = f"{prev[:-trailing]}{PRE_WRAP}{prev[-trailing:]}</span>"
        out.append(wrapped)
        last = len(out) - 1
        last_space = token.endswith(" ")
    return "".join(out)
