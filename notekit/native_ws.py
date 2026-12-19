"""A native working set: a note's text as the database holds it, for editing.

`read --format native` writes
`note.txt`, the note's text with each link as `[label](url)` and each
attachment as a token, and `meta.json`, what the text was when read.
`edit --path native` parses the edited `note.txt` back, checks every token
is still there, once, in order, and plans the difference as the helper's
`apply` operations (`native_text`).

The format:

- a link is `[label](url)`; inside a label `\\`, `[`, `]` and `⟦` are
  escaped with a backslash, and inside a url `\\` and `)`;
- an attachment is `⟦kind N⟧` or `⟦kind N detail⟧`, N counting from 1 in
  document order: `⟦image 1⟧`, `⟦tag 2 #hub⟧`, `⟦note-link 3 → Weekend⟧`.
  The detail is for the reader and is ignored when parsing;
- a checklist item's line starts with `- [ ] `, or `- [x] ` when ticked;
- anywhere else, a literal `\\`, `[`, `]`, `⟦` or `⟧` is escaped.

A token must survive the edit: same number, same order, once. Adding,
removing or moving an attachment is not done natively yet, and is refused.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import native_text, protobuf
from .db import IMAGE_UTIS, Note

FORMAT = "notekit-native-1"
OPEN, CLOSE = "\u27e6", "\u27e7"
OBJ = protobuf.OBJECT_REPLACEMENT
TOKEN = re.compile(OPEN + r"([a-z][a-z-]*) (\d+)(?: [^" + CLOSE + r"]*)?" + CLOSE)
#: A new image in note.txt: `⟦image + /path/to/photo.png⟧`.
NEW_IMAGE = re.compile(OPEN + r"image \+ ([^" + CLOSE + r"]+)" + CLOSE)
SPECIAL = "\\[]" + OPEN + CLOSE


class FormatError(ValueError):
    pass


def _kind(uti: str | None) -> str:
    uti = uti or ""
    if uti.endswith("hashtag"):
        return "tag"
    if uti.endswith("inlinetextattachment.link"):
        return "note-link"
    if uti.endswith("inlinetextattachment.mention"):
        return "mention"
    if uti == "com.apple.notes.table":
        return "table"
    if uti == "public.url":
        return "preview"
    if uti in IMAGE_UTIS:
        return "image"
    return "attachment"


@dataclass
class Rendered:
    text: str
    #: Per Python character of `text`: the URL it links to, or None.
    urls: list[str | None]
    #: (index, identifier, uti, kind) of each attachment, in order.
    attachments: list[tuple[int, str, str | None, str]] = field(default_factory=list)
    #: Per line of `text`: True for a ticked checklist item, False for one not
    #: ticked, None for any other paragraph. Empty means none anywhere.
    checks: list[bool | None] = field(default_factory=list)


UNTICKED, TICKED = "- [ ] ", "- [x] "


def line_checks(text: str, styles: list[bytes]) -> list[bool | None]:
    """Each line's checklist state, from the style of its first unit, or of
    its new line when it is empty."""
    out: list[bool | None] = []
    unit = 0
    for line in text.split("\n"):
        style = styles[unit] if unit < len(styles) else b""
        out.append(protobuf.checklist_state(style))
        unit += native_text.utf16_len(line) + 1
    return out


def _utf16_starts(text: str) -> list[int]:
    """The UTF-16 offset of each Python character, and one past the end."""
    out, units = [], 0
    for ch in text:
        out.append(units)
        units += 2 if ord(ch) > 0xFFFF else 1
    out.append(units)
    return out


def note_state(blob: bytes) -> Rendered:
    """The note's text, the URL of each character, and its attachments."""
    text = protobuf.note_text(blob)
    starts = _utf16_starts(text)
    index_of = {u: i for i, u in enumerate(starts)}
    urls: list[str | None] = [None] * len(text)
    for lk in protobuf.links(blob):
        a, b = index_of.get(lk.start), index_of.get(lk.end)
        if a is None or b is None:
            raise FormatError("a link does not start or end on a character boundary")
        for i in range(a, b):
            urls[i] = lk.url
    runs = protobuf.attachment_runs(blob)
    attachments = []
    for n, run in enumerate(runs, 1):
        attachments.append((n, run.identifier, run.uti, _kind(run.uti)))
    if text.count(OBJ) != len(runs):
        raise FormatError(f"the text holds {text.count(OBJ)} attachment characters "
                          f"and the runs {len(runs)}")
    checks = line_checks(text, protobuf.paragraph_styles(blob))
    return Rendered(text, urls, attachments,
                    checks if any(c is not None for c in checks) else [])


def _escape(s: str, extra: str = "") -> str:
    return "".join("\\" + ch if ch in SPECIAL + extra else ch for ch in s)


def render(state: Rendered, details: dict[str, str] | None = None) -> str:
    """note.txt for a note."""
    details = details or {}
    out = []
    att = iter(state.attachments)
    i = 0
    text, urls = state.text, state.urls

    def piece(j: int) -> str:
        ch = text[j]
        if ch == OBJ:
            n, ident, _uti, kind = next(att)
            detail = details.get(ident)
            return f"{OPEN}{kind} {n}{' ' + detail if detail else ''}{CLOSE}"
        return _escape(ch)

    while i < len(text):
        url = urls[i]
        if url is None:
            out.append(piece(i))
            i += 1
            continue
        j = i
        label = []
        while j < len(text) and urls[j] == url:
            label.append(piece(j))
            j += 1
        out.append("[" + "".join(label) + "](" + url.replace("\\", "\\\\").replace(")", "\\)") + ")")
        i = j
    rendered = "".join(out)
    if not state.checks:
        return rendered
    lines = rendered.split("\n")
    if len(lines) != len(state.checks):
        raise FormatError("a link label spans a new line; this note cannot be shown as note.txt")
    return "\n".join(
        (TICKED if c else UNTICKED) + line if c is not None else line
        for line, c in zip(lines, state.checks))


@dataclass
class Parsed:
    text: str
    urls: list[str | None]
    #: The token numbers in the order they appear.
    tokens: list[int]
    #: Per line, as Rendered.checks; empty when no line is an item.
    checks: list[bool | None] = field(default_factory=list)
    #: Per attachment character of `text`, in order: the token number of an
    #: attachment the note holds, or the path of a new image.
    objects: list[int | str] = field(default_factory=list)


def parse(source: str) -> Parsed:
    """note.txt back into text, a URL per character, its tokens, and which
    lines are checklist items."""
    checks: list[bool | None] = []
    lines = []
    for line in source.split("\n"):
        if line.startswith(UNTICKED) or line == UNTICKED.rstrip():
            checks.append(False)
            line = line[len(UNTICKED):]
        elif line[:6].lower() == TICKED or line.lower() == TICKED.rstrip():
            checks.append(True)
            line = line[len(TICKED):]
        else:
            checks.append(None)
        lines.append(line)
    parsed = _parse_text("\n".join(lines))
    parsed.checks = checks if any(c is not None for c in checks) else []
    return parsed


def _parse_text(source: str) -> Parsed:
    text: list[str] = []
    urls: list[str | None] = []
    tokens: list[int] = []
    objects: list[int | str] = []
    i = 0
    link: str | None = None
    label_start: int | None = None

    while i < len(source):
        ch = source[i]
        if ch == "\\" and i + 1 < len(source):
            text.append(source[i + 1])
            urls.append(None)
            i += 2
            continue
        if ch == OPEN:
            new = NEW_IMAGE.match(source, i)
            if new:
                if label_start is not None:
                    raise FormatError("a new image cannot be inside a link's [label]")
                text.append(OBJ)
                urls.append(None)
                objects.append(new.group(1).strip())
                i = new.end()
                continue
            m = TOKEN.match(source, i)
            if not m:
                raise FormatError(f"an unescaped {OPEN} that is not a token, at character {i}")
            text.append(OBJ)
            urls.append(None)
            tokens.append(int(m.group(2)))
            objects.append(int(m.group(2)))
            i = m.end()
            continue
        if ch == CLOSE:
            raise FormatError(f"an unescaped {CLOSE} at character {i}")
        if ch == "[" and label_start is None:
            label_start = len(text)
            i += 1
            continue
        if ch == "]" and label_start is not None:
            if not source.startswith("(", i + 1):
                raise FormatError(f"a [label] with no (url) after it, at character {i}")
            j = i + 2
            url_chars = []
            while j < len(source) and source[j] != ")":
                if source[j] == "\\" and j + 1 < len(source):
                    url_chars.append(source[j + 1])
                    j += 2
                    continue
                url_chars.append(source[j])
                j += 1
            if j >= len(source):
                raise FormatError(f"a link's (url) is not closed, at character {i}")
            link = "".join(url_chars)
            if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", link):
                raise FormatError(f"not a URL: {link!r}")
            for k in range(label_start, len(text)):
                urls[k] = link
            label_start = None
            link = None
            i = j + 1
            continue
        if ch in "[]":
            raise FormatError(f"an unescaped {ch} at character {i}")
        text.append(ch)
        urls.append(None)
        i += 1
    if label_start is not None:
        raise FormatError("a [ that is never closed")
    return Parsed("".join(text), urls, tokens, objects=objects)


# ---- planning an edit --------------------------------------------------


def _u16(s: str) -> int:
    return native_text.utf16_len(s)


def _ratio(a: str, b: str) -> float:
    """How much of the shorter line the longer keeps: 1.0 when one is the
    other with something added, which is the commonest edit of a line."""
    if not a or not b:
        return 0.5  # an empty line pairs with anything: it is filled, not replaced
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return sum(m.size for m in blocks) / min(len(a), len(b))


def _pairs(old: list[str], new: list[str]) -> list[tuple[int | None, int | None]]:
    """Pair the lines of a changed block, as difflib's ndiff does: the most
    similar pair first, then each side of it. A line holding an attachment
    pairs only with one holding as many, and before any other."""
    if not old:
        return [(None, j) for j in range(len(new))]
    if not new:
        return [(i, None) for i in range(len(old))]
    nd = _ndiff_pairs(old, new)
    if len(old) == len(new) and all(a.count(OBJ) == b.count(OBJ) for a, b in zip(old, new)):
        # As many lines as before: each was edited where it stands, and keeps
        # its style, a heading's text changed staying a heading; unless the
        # lines match better shifted, as when one is deleted and one added.
        by_index = [(i, i) for i in range(len(old))]

        def score(pairs):
            return sum(_ratio(old[i], new[j]) for i, j in pairs
                       if i is not None and j is not None)

        return nd if score(nd) > score(by_index) + 1e-9 else by_index
    return nd


def _ndiff_pairs(old: list[str], new: list[str]) -> list[tuple[int | None, int | None]]:
    """The most similar pair first, then each side of it, as ndiff does."""
    if not old:
        return [(None, j) for j in range(len(new))]
    if not new:
        return [(i, None) for i in range(len(old))]
    best, bi, bj = 0.0, None, None
    for i, a in enumerate(old):
        for j, b in enumerate(new):
            if a.count(OBJ) != b.count(OBJ):
                continue
            ratio = _ratio(a, b) + (1.0 if OBJ in a else 0.0)
            if ratio > best:
                best, bi, bj = ratio, i, j
    if bi is None or best < 0.5:
        return [(i, None) for i in range(len(old))] + [(None, j) for j in range(len(new))]
    right = _pairs(old[bi + 1:], new[bj + 1:])
    return _pairs(old[:bi], new[:bj]) + [(bi, bj)] + [
        (None if i is None else i + bi + 1, None if j is None else j + bj + 1)
        for i, j in right]


@dataclass
class _Op:
    start: int  # Python index into the old text
    end: int
    runs: list[native_text.Run]
    #: For each run, the old character whose paragraph it joins, or None.
    refs: list[int | None] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.refs:
            self.refs = [
                self.start - 1 if r.style == "before" else self.start if r.style == "old"
                else self.end if r.style == "after" else None
                for r in self.runs
            ]


#: Placeholder mode for the new line that separates a line added after the
#: last one: it ends whichever paragraph comes before it in its operation.
_SEP = "sep"


def _runs(text: str, urls: list, style: str) -> list[native_text.Run]:
    out: list[native_text.Run] = []
    for ch, url in zip(text, urls):
        if out and out[-1].link == url:
            out[-1].text += ch
        else:
            out.append(native_text.Run(ch, url, style))
    return out


def plan_text(old_text: str, old_urls: list, new_text: str, new_urls: list,
              inverse: bool = True, old_checks: list | None = None,
              new_checks: list | None = None) -> native_text.Plan:
    """The helper operations that turn one text, with its links, into another.

    It diffs by paragraph, so an existing paragraph keeps its own style: a
    line that pairs with one in the new text is edited inside, a new line
    goes in whole as a body paragraph, and a line gone is deleted whole, with
    one of the new lines around it. No operation touches an attachment
    character, and the plan is replayed here before it is sent.
    """
    old_lines, new_lines = old_text.split("\n"), new_text.split("\n")
    k = len(old_lines)
    checked = bool(old_checks or new_checks)
    old_checks = list(old_checks or [None] * k)
    new_checks = list(new_checks or [None] * len(new_lines))
    if len(old_checks) != k or len(new_checks) != len(new_lines):
        raise FormatError("the checklist states do not match the lines")
    todos: list[tuple[int, bool, bool]] = []
    #: (old start, old end, new start, new end, mode) of each paragraph that
    #: turns into a checklist item or back, in Python indexes.
    restyles: list[tuple[int, int, int, int, str]] = []

    def mode(j: int) -> str:
        c = new_checks[j]
        return "body" if c is None else "todo-done" if c else "todo"

    o_start = [0]
    for line in old_lines:
        o_start.append(o_start[-1] + len(line) + 1)
    n_start = [0]
    for line in new_lines:
        n_start.append(n_start[-1] + len(line) + 1)
    end = len(old_text)
    ops: list[_Op] = []
    links: list[tuple[int, int, str | None]] = []

    def equal_chars(oi: int, ni: int, n: int) -> None:
        i = 0
        while i < n:
            if old_urls[oi + i] == new_urls[ni + i]:
                i += 1
                continue
            j = i
            while (j < n and old_urls[oi + j] != new_urls[ni + j]
                   and new_urls[ni + j] == new_urls[ni + i]):
                j += 1
            links.append((oi + i, oi + j, new_urls[ni + i]))
            i = j

    def intra(i: int, j: int) -> None:
        a, b = old_lines[i], new_lines[j]
        oi, ni = o_start[i], n_start[j]
        oparts, nparts = a.split(OBJ), b.split(OBJ)
        if len(oparts) != len(nparts):
            raise FormatError("a line's attachments changed")
        ooff = noff = 0
        for part, (sa, sb) in enumerate(zip(oparts, nparts)):
            sm = difflib.SequenceMatcher(None, sa, sb, autojunk=False)
            for tag, x1, x2, y1, y2 in sm.get_opcodes():
                if tag == "equal":
                    equal_chars(oi + ooff + x1, ni + noff + y1, x2 - x1)
                    continue
                p = ooff + x1
                # Which paragraph the new characters join: this line's own,
                # through a character of it next to the change.
                if p > 0:
                    style = "before"
                elif x2 > x1:
                    style = "old"
                elif p < len(a) or i < k - 1:
                    style = "after"
                else:
                    style = "body"  # an empty last line, being filled
                ops.append(_Op(oi + p, oi + ooff + x2,
                               _runs(sb[y1:y2], new_urls[ni + noff + y1:ni + noff + y2],
                                     style)))
            ooff += len(sa) + 1
            noff += len(sb) + 1
            if part < len(oparts) - 1:
                equal_chars(oi + ooff - 1, ni + noff - 1, 1)  # the attachment
        if i < k - 1 and j < len(new_lines) - 1:
            equal_chars(oi + len(a), ni + len(b), 1)  # the new line
        check_change(i, j)

    def check_change(i: int, j: int) -> None:
        """A line kept, or edited in place, whose mark changed: a tick, or a
        restyle into an item or back."""
        was, now = old_checks[i], new_checks[j]
        if was == now:
            return
        oi, ni = o_start[i], n_start[j]
        if oi >= len(old_text):
            raise FormatError("an empty last line cannot be ticked, or turned into a "
                              "checklist item or back: write some text on it")
        if was is None or now is None:
            if i == 0 or j == 0:
                # Notes shows the first line as the title whatever style it
                # holds, often none, so an undo could not bring it back.
                raise FormatError("the first line is the title, and cannot be turned into "
                                  "a checklist item or back")
            restyles.append((oi, oi + len(old_lines[i]) + (1 if i < k - 1 else 0),
                             ni, ni + len(new_lines[j]) + (1 if j < len(new_lines) - 1 else 0),
                             mode(j)))
        else:
            todos.append((oi, now, was))

    def delete(g1: int, g2: int) -> None:
        for i in range(g1, g2):
            if OBJ in old_lines[i]:
                raise FormatError("a line holding an attachment would be deleted")
        if g2 < k:
            ops.append(_Op(o_start[g1], o_start[g2], []))
        elif g1 > 0:
            ops.append(_Op(o_start[g1] - 1, end, []))
        else:
            ops.append(_Op(0, end, []))

    def insert(at_line: int, lines: list[int], lead: bool = True) -> None:
        for j in lines:
            if OBJ in new_lines[j]:
                raise FormatError("a line holding an attachment would be added")
        if at_line < k:
            runs: list[native_text.Run] = []
            for j in lines:
                runs += _runs(new_lines[j] + "\n",
                              new_urls[n_start[j]:n_start[j] + len(new_lines[j])] + [None],
                              mode(j))
            ops.append(_Op(o_start[at_line], o_start[at_line], runs))
        else:
            # After the last line: a new line before each, except when no old
            # line is left for the first to follow.
            runs = []
            for n, j in enumerate(lines):
                if n:
                    # It ends the new line before it, in that line's style.
                    runs.append(native_text.Run("\n", None, mode(lines[n - 1])))
                elif lead and old_lines[-1] == "":
                    # The old last line is empty and has no character of its
                    # own: the new line starts a paragraph there, it does
                    # not end the one above.
                    runs.append(native_text.Run("\n", None, "body"))
                elif lead:
                    runs.append(native_text.Run("\n", None, _SEP))
                runs += _runs(new_lines[j], new_urls[n_start[j]:n_start[j] + len(new_lines[j])],
                              mode(j))
            ops.append(_Op(end, end, runs, refs=[None] * len(runs)))

    # By text alone: a line whose mark changed is still the same line, and
    # its tick or restyle is planned once it is paired.
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for d in range(i2 - i1):
                both_end = i1 + d < k - 1 and j1 + d < len(new_lines) - 1
                n = len(old_lines[i1 + d]) + (1 if both_end else 0)
                equal_chars(o_start[i1 + d], n_start[j1 + d], n)
                check_change(i1 + d, j1 + d)
            continue
        pending_del: list[int] = []
        pending_ins: list[int] = []
        at_line = i1

        def flush() -> None:
            everything = bool(pending_del) and pending_del[0] == 0 and pending_del[-1] == k - 1
            if pending_del:
                delete(pending_del[0], pending_del[-1] + 1)
            if pending_ins:
                insert(pending_del[-1] + 1 if pending_del else at_line, pending_ins,
                       lead=not everything)
            pending_del.clear()
            pending_ins.clear()

        for a, b in _pairs(old_lines[i1:i2], new_lines[j1:j2]):
            if a is not None and b is not None:
                flush()
                intra(i1 + a, j1 + b)
                at_line = i1 + a + 1
            elif a is not None:
                if pending_ins:
                    flush()
                pending_del.append(i1 + a)
                at_line = i1 + a + 1
            else:
                pending_ins.append(j1 + b)
        flush()

    # Operations that touch become one, in the order they were made, and a
    # separator takes the mode of the paragraph it ends.
    ops.sort(key=lambda o: (o.start, o.end))
    merged: list[_Op] = []
    for op in ops:
        if merged and merged[-1].end == op.start:
            merged[-1].end = op.end
            merged[-1].runs += op.runs
            merged[-1].refs += op.refs
        else:
            merged.append(op)
    # Name each joined paragraph again from the merged range: the character a
    # run joins may now be the one before it, the first one it replaces, or
    # the one after; one inside the range is gone, and the run is body text.
    for op in merged:
        for run, ref in zip(op.runs, op.refs):
            if ref is None or run.style == _SEP:
                continue
            if ref == op.start - 1:
                run.style = "before"
            elif ref == op.start and op.end > op.start:
                run.style = "old"
            elif ref == op.end and op.end < len(old_text):
                run.style = "after"
            else:
                run.style = "body"
    for op in merged:
        for n, run in enumerate(op.runs):
            if run.style != _SEP:
                continue
            prev = op.runs[n - 1] if n else None
            if prev is None:
                # It ends the paragraph the operation starts in: the one
                # before it when the operation starts inside a line, or the
                # line whose text the operation replaces when it starts one.
                if op.start > 0 and old_text[op.start - 1] != "\n":
                    run.style = "before"
                elif op.end > op.start:
                    run.style = "old"
                else:
                    run.style = "body"
            elif prev.text.endswith("\n"):
                run.style = "body"
            else:
                # It ends the paragraph the run before it is in.
                run.style = prev.style

    starts = _utf16_starts(old_text)
    helper_ops: list[dict] = []
    new_ranges: list[tuple[int, int]] = []
    old_ranges: list[tuple[int, int]] = []
    shift = 0
    pieces: list[str] = []
    last = 0
    for op in merged:
        old_piece = old_text[op.start:op.end]
        runs = [r for r in op.runs if r.text]
        added = "".join(r.text for r in runs)
        if not old_piece and not added:
            continue
        a, z = starts[op.start], starts[op.end]
        helper_ops.append({"op": "replace", "at": a, "length": z - a, "old": old_piece,
                           "runs": [r.as_op() for r in runs]})
        if added:
            new_ranges.append((a + shift, a + shift + _u16(added)))
        if z > a:
            old_ranges.append((a, z))
        shift += _u16(added) - (z - a)
        pieces += [old_text[last:op.start], added]
        last = op.end
    pieces.append(old_text[last:])
    if "".join(pieces) != new_text:
        raise FormatError("the plan does not give the edited text; nothing was written")
    for s, e, url in links:
        helper_ops.append({"op": "link", "at": starts[s], "length": starts[e] - starts[s],
                           "url": url})
    for at, done, was in todos:
        helper_ops.append({"op": "todo", "at": starts[at], "length": 0, "done": done,
                           "was": was})
    nstarts = _utf16_starts(new_text)
    for o1, _, _, _, style in restyles:
        helper_ops.append({"op": "restyle", "at": starts[o1], "length": 0, "style": style})

    links_after = []
    i = 0
    while i < len(new_text):
        if new_urls[i] is None:
            i += 1
            continue
        j = i
        while j < len(new_text) and new_urls[j] == new_urls[i]:
            j += 1
        links_after.append((nstarts[i], nstarts[j] - nstarts[i], new_urls[i]))
        i = j
    plan = native_text.Plan(
        before_text=old_text, after_text=new_text, ops=helper_ops,
        new_ranges=new_ranges, links_after=links_after, old_ranges=old_ranges,
        checks_after=new_checks if checked else None,
        restyled_old=[(starts[o1], starts[o2]) for o1, o2, _, _, _ in restyles],
        restyled_new=[(nstarts[n1], nstarts[n2]) for _, _, n1, n2, _ in restyles],
    )
    if inverse:
        plan.inverse_plan = plan_text(new_text, new_urls, old_text, old_urls, inverse=False,
                                      old_checks=new_checks if checked else None,
                                      new_checks=old_checks if checked else None)
        plan.inverse = plan.inverse_plan.ops
    return plan


#: Private-use characters stand for an image taken out (in the text before)
#: or a new one (in the text after) while planning, so the planner deletes or
#: inserts them as it does text, and leaves every other attachment alone.
_GONE, _NEW, _SPAN = 0xE000, 0xE800, 0x800


def plan_edit(state: Rendered, parsed: Parsed) -> native_text.Plan:
    """The plan for an edited note.txt, once its tokens are checked.

    Every token stays once and in order, except an image's, which may go: the
    image is taken out, marked for deletion as Notes marks it. A new image is
    `⟦image + /path/to/file⟧`, added from that file.
    """
    n = len(state.attachments)
    kept = parsed.tokens
    missing = sorted(set(range(1, n + 1)) - set(kept))
    extra = sorted(set(kept) - set(range(1, n + 1)))
    in_order = kept == sorted(set(kept))
    stuck = [m for m in missing if state.attachments[m - 1][3] != "image"]
    if extra or not in_order or stuck:
        what = []
        if stuck:
            what.append("missing " + ", ".join(
                f"{OPEN}{state.attachments[m - 1][3]} {m}{CLOSE}" for m in stuck))
        if extra:
            what.append("unknown " + ", ".join(str(e) for e in extra))
        if not in_order:
            what.append("in another order, or twice")
        raise FormatError(
            "every attachment token must stay in note.txt, once and in order, except "
            "an image's, which may be deleted: " + "; ".join(what) + ". Moving an "
            "attachment, or taking out one that is not an image, is not built.")
    new_images = [o for o in parsed.objects if isinstance(o, str)]
    if len(new_images) >= _SPAN or n >= _SPAN:
        raise FormatError("too many attachments for one native edit")
    for path in new_images:
        problem = native_text.image_file_problem(path)
        if problem:
            raise FormatError(problem)
    if new_images:
        k = 0
        for line in parsed.text.split("\n"):
            for _ in range(line.count(OBJ)):
                if isinstance(parsed.objects[k], str) and line != OBJ:
                    # Notes breaks the line around an image, so the result
                    # would not be the text planned.
                    raise FormatError("a new image must be on a line of its own in note.txt: "
                                      f"{OPEN}image + {parsed.objects[k]}{CLOSE}")
                k += 1
    text, urls, checks = parsed.text, parsed.urls, parsed.checks
    if checks and checks[-1] is not None or (new_images and text.endswith(OBJ)):
        # Notes ends a note whose last paragraph is a checklist item, or an
        # attachment, with a new line, and adds one when it is missing; plan
        # it, so the result is the text planned.
        text, urls = text + "\n", urls + [None]
        checks = (checks + [None]) if checks else []
    if not missing and not new_images:
        return plan_text(state.text, state.urls, text, urls,
                         old_checks=state.checks or None, new_checks=checks or None)

    def private(t: str) -> bool:
        return any(_GONE <= ord(c) < _NEW + _SPAN for c in t)

    if private(state.text) or private(text):
        raise FormatError("the note holds private-use characters, so images cannot be "
                          "added or taken out natively")
    gone = set(missing)
    old_marked, k = [], 0
    for ch in state.text:
        if ch == OBJ:
            k += 1
            old_marked.append(chr(_GONE + k - 1) if k in gone else OBJ)
        else:
            old_marked.append(ch)
    new_marked, k = [], 0
    for ch in text:
        if ch == OBJ:
            obj = parsed.objects[k]
            k += 1
            new_marked.append(chr(_NEW + new_images.index(obj)) if isinstance(obj, str) else OBJ)
        else:
            new_marked.append(ch)
    identities = [a[1].upper() for a in state.attachments]
    paths = [str(Path(p).expanduser().resolve()) for p in new_images]
    plan = plan_text("".join(old_marked), state.urls, "".join(new_marked), urls,
                     old_checks=state.checks or None, new_checks=checks or None)
    return _with_images(plan, identities, paths)


def _new_offset(ops: list[dict], at: int) -> int | None:
    """Where a character the replace operations keep, at UTF-16 offset `at`
    before them, is after them; None when an operation covers it."""
    shift = 0
    for op in sorted((o for o in ops if o["op"] == "replace"), key=lambda o: o["at"]):
        if op["at"] + op["length"] <= at and not (op["length"] == 0 and op["at"] == at):
            shift += native_text.utf16_len("".join(r["text"] for r in op["runs"])) - op["length"]
        elif op["at"] <= at < op["at"] + op["length"]:
            return None
        elif op["at"] == at and op["length"] == 0:
            shift += native_text.utf16_len("".join(r["text"] for r in op["runs"]))
    return at + shift


def _with_images(plan: native_text.Plan, identities: list[str], paths: list[str],
                 forward: bool = True) -> native_text.Plan:
    """A plan made with private-use characters for images, turned back into
    attachment characters: a replace over an image taken out names it, and a
    new image's character is a run of its own. In the undo, the images added
    are taken out (named from the saved note) and those taken out put back."""
    def real(t: str) -> str:
        return "".join(OBJ if _GONE <= ord(c) < _NEW + _SPAN else c for c in t)

    gone_in, new_in = (_GONE, _NEW) if forward else (_NEW, _GONE)
    ops = []
    for op in plan.ops:
        if op["op"] != "replace":
            ops.append(op)
            continue
        old = op["old"]
        # Forward, the images taken out are known; in the undo they are the
        # ones the edit added, named from the saved note (with_detach).
        detach = [identities[ord(c) - _GONE] for c in old
                  if _GONE <= ord(c) < _NEW] if forward else []
        runs = []
        for r in op["runs"]:
            piece = ""
            for c in r["text"]:
                if _GONE <= ord(c) < _NEW + _SPAN:
                    if piece:
                        runs.append({**r, "text": piece})
                        piece = ""
                    base = {k: v for k, v in r.items() if k not in ("text", "link")}
                    if ord(c) >= _NEW and forward:
                        runs.append({**base, "text": OBJ, "image": paths[ord(c) - _NEW]})
                    elif ord(c) < _NEW and not forward:
                        runs.append({**base, "text": OBJ, "attachment": identities[ord(c) - _GONE]})
                    else:
                        raise FormatError("an image would be moved, not added")
                else:
                    piece += c
            if piece:
                runs.append({**r, "text": piece})
        new_op = {**op, "old": real(old), "runs": runs}
        if detach:
            new_op["detach"] = detach
        ops.append(new_op)
    before, after = real(plan.before_text), real(plan.after_text)
    # An image taken out that leaves its line empty: Notes gives that empty
    # line the style of the paragraph above, so its new line is
    # left out of the comparison, as a restyled paragraph's is.
    emptied_old, emptied_new = [], []
    # Forward, the images taken out; in the undo, the ones the edit added.
    starts = _utf16_starts(plan.before_text)
    units = after.encode("utf-16-le")
    for i, c in enumerate(plan.before_text):
        if (gone_in <= ord(c) < gone_in + _SPAN
                and (i == 0 or plan.before_text[i - 1] == "\n")
                and plan.before_text[i + 1:i + 2] == "\n"):
            at = starts[i + 1]
            moved = _new_offset(plan.ops, at)
            if moved is not None and units[moved * 2:moved * 2 + 2] == b"\n\x00":
                emptied_old.append((at, at + 1))
                emptied_new.append((moved, moved + 1))
    added = sum(1 for c in plan.after_text if new_in <= ord(c) < new_in + _SPAN)
    removed = sum(1 for c in plan.before_text if gone_in <= ord(c) < gone_in + _SPAN)
    out = native_text.Plan(
        before_text=before, after_text=after, ops=ops, new_ranges=plan.new_ranges,
        links_after=plan.links_after, old_ranges=plan.old_ranges,
        checks_after=plan.checks_after, restyled_old=plan.restyled_old + emptied_old,
        restyled_new=plan.restyled_new + emptied_new, images_added=added,
        images_removed=removed)
    if forward and plan.inverse_plan is not None:
        out.inverse_plan = _with_images(plan.inverse_plan, identities, paths, forward=False)
        out.inverse = out.inverse_plan.ops
    return out


def create_runs(parsed: Parsed) -> tuple[list[native_text.Run], str, list[bool | None]]:
    """The helper's runs for a new note from note.txt: the first line in
    the title style, then body text and checklist items. Returns the runs,
    the text they make, and each line's checklist state."""
    if parsed.objects or OBJ in parsed.text:
        raise FormatError("a new note cannot hold an attachment token: create it "
                          "from text, then add images with append --image --path native")
    text, urls = parsed.text, list(parsed.urls)
    lines = text.split("\n")
    checks = list(parsed.checks or [None] * len(lines))
    if not lines[0].strip():
        raise FormatError("the first line is the title, and it is empty")
    if checks[0] is not None:
        raise FormatError("the first line is the title, and cannot be a checklist item")
    if checks[-1] is not None:
        # As in plan_edit: Notes ends a note on a checklist item with a new line.
        text, urls, checks = text + "\n", urls + [None], checks + [None]
        lines.append("")
    runs: list[native_text.Run] = []
    at = 0
    for n, line in enumerate(lines):
        mode = "title" if n == 0 else {None: "body", False: "todo", True: "todo-done"}[checks[n]]
        end = at + len(line)
        piece = line + ("\n" if n < len(lines) - 1 else "")
        piece_urls = urls[at:end] + ([None] if n < len(lines) - 1 else [])
        runs += _runs(piece, piece_urls, mode)
        at = end + 1
    return runs, text, checks


# ---- the working set on disk --------------------------------------------

NOTE_TXT = "note.txt"
META_JSON = "meta.json"


def details(note: Note) -> dict[str, str]:
    """What a token shows after its number: a tag's name, a note-link's
    title, an image's file name. For the reader only."""
    out: dict[str, str] = {}
    for a in note.attachments:
        if not a.identifier:
            continue
        if a.is_hashtag and a.hashtag_name:
            name = a.hashtag_name
            out[a.identifier] = name if name.startswith("#") else "#" + name
        elif a.is_note_link:
            out[a.identifier] = "\u2192 " + (a.alt_text or a.target_note_uuid or "a note")
        elif a.filename:
            out[a.identifier] = a.filename
        elif a.title:
            out[a.identifier] = a.title
    # A detail never holds a closing bracket or a new line: it would end the
    # token, or split its line.
    return {k: v.replace(CLOSE, ")").replace("\n", " ")[:80] for k, v in out.items()}


def write_working_set(out: Path, note: Note, identifier: str, blob: bytes) -> Rendered:
    state = note_state(blob)
    out.mkdir(parents=True, exist_ok=True)
    (out / NOTE_TXT).write_text(render(state, details(note)), encoding="utf-8")
    meta = {
        "format": FORMAT,
        "note_pk": note.pk,
        "identifier": identifier,
        "title": note.title,
        "text_sha256": native_text.sha256(state.text),
        # Each line's checklist state, so a tick made elsewhere after the read
        # refuses the edit rather than being undone by it.
        "checks": state.checks,
        "attachments": [
            {"n": n, "kind": kind, "identifier": ident, "uti": uti}
            for n, ident, uti, kind in state.attachments
        ],
    }
    (out / META_JSON).write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
                                 encoding="utf-8")
    return state


def is_working_set(src: Path) -> bool:
    return (src / NOTE_TXT).exists() and (src / META_JSON).exists()


def read_working_set(src: Path) -> tuple[dict, Parsed]:
    if not is_working_set(src):
        raise FormatError(f"{src} is not a native working set: no {NOTE_TXT} and {META_JSON}. "
                          "Make one with `notekit read NOTE --format native --out DIR`.")
    meta = json.loads((src / META_JSON).read_text(encoding="utf-8"))
    if meta.get("format") != FORMAT:
        raise FormatError(f"{src / META_JSON} is format {meta.get('format')!r}, "
                          f"not {FORMAT!r}")
    return meta, parse((src / NOTE_TXT).read_text(encoding="utf-8"))
