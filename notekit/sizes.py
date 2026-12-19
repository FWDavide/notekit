"""An attachment's View As size, which no body write carries.

Notes keeps sizes in two places, neither in the note's text: an
attachment's own size, a register on its row, and the note's setting, which
View > Attachment View > Set All sets and every attachment without a size of its
own displays at. The paste path, the only one that writes images, recreates
every attachment without its own size, and the note's setting survives it,
so after a paste every attachment displays at the note's setting. An edit puts
the sizes back natively. Where nothing can (`--finish ui`, and a create), a
paste write that would change one refuses unless the user accepts the loss
with `--allow-size-loss`.

Scope: images and link previews, the attachments the paste path recreates.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import decompose, protobuf
from .db import Note, Store

DEFAULT = protobuf.DEFAULT_VIEW_SIZE
ALLOW = "--allow-size-loss"


@dataclass(frozen=True)
class Sized:
    """One image or link preview anchored in the text, and its size.

    `size` is what it displays at; `own` is its own size, None when it takes
    the note's setting. Defaulted so a working set written before `own` was
    recorded still loads.
    """

    position: int
    identifier: str
    kind: str
    uti: str | None
    size: str
    own: str | None = None


def in_scope(attachment) -> bool:
    return attachment.is_image or attachment.is_url_preview


def located(note: Note, blob: bytes | None) -> list[Sized]:
    """Every image and link preview in the text, in order, with its size.

    Matched through the attachment runs, so a row that outlived its anchor is
    left out, the same as the oracle's other counts.
    """
    by_id = {
        a.identifier.upper(): a
        for a in note.attachments
        if a.identifier and in_scope(a)
    }
    out = []
    for run in protobuf.attachment_runs(blob) if blob else []:
        att = by_id.get(run.identifier.upper())
        if att is None:
            continue
        out.append(
            Sized(
                position=run.start,
                identifier=att.identifier,
                kind="image" if att.is_image else "link-preview",
                uti=att.uti,
                size=att.view_size or note.attachment_view,
                own=att.view_size,
            )
        )
    return out


def located_in(store: Store, note: Note) -> list[Sized]:
    return located(note, store.body_blob(note.pk))


def at_risk(found: list[Sized], follows: str = DEFAULT) -> list[Sized]:
    """The ones a paste would change.

    `follows` is what every attachment displays at after the paste: the note's
    setting for an edit, which the paste keeps, and Large for a create, since a
    new note starts there.
    """
    return [s for s in found if s.size != follows]


def phrase(found: list[Sized]) -> str:
    """`3 images Small`, `2 images Small and 1 link preview Medium`."""
    counts = Counter((s.kind, s.size) for s in found)
    parts = []
    for (kind, size), n in sorted(counts.items()):
        noun = kind.replace("-", " ") + ("s" if n != 1 else "")
        parts.append(f"{n} {noun} {size.capitalize()}")
    if not parts:
        return "none"
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def refusal_ui(want: "Wanted", follows: str) -> str:
    """Why a paste edit with sizes to put back refuses when the UI would finish it."""
    images = sum(1 for size in want.images if size != follows)
    links = sum(1 for size in want.links if size != follows)
    what = " and ".join(p for p in (images and f"{images} image(s)",
                                     links and f"{links} link preview(s)") if p)
    return (
        f"View As sizes: {what} would need setting after the paste, which notekit "
        f"does natively, and `--finish ui` asks for the UI, which cannot set them "
        f"yet. Leave out --finish ui, or pass {ALLOW} "
        f"to write anyway and set them again in Notes."
    )


def summary(found: list[Sized], follows: str = DEFAULT) -> str:
    """For `inspect`: the note's setting when it is not Large, and the exceptions."""
    apart = at_risk(found, follows)
    if follows == DEFAULT:
        return phrase(apart) if apart else "all Large"
    head = f"the note is set to {follows.capitalize()}"
    return f"{head}; set apart from it: {phrase(apart)}" if apart else head


def refusal(found: list[Sized], follows: str = DEFAULT, source: str = "this note has") -> str:
    """Why a paste write is refused, naming what it would change."""
    risky = at_risk(found, follows)
    return (
        f"View As sizes: {source} {phrase(risky)}. A paste recreates every "
        f"attachment without its own size, so each comes back at the note's "
        f"setting, {follows.capitalize()}: notekit cannot put sizes back on "
        f"this path. Pass {ALLOW} to write anyway and set them again "
        f"in Notes."
    )


def changes(before: list[str], after: list[str]) -> list[str]:
    """What happened to the sizes, positionally when the counts agree."""
    if before == after:
        return []
    if len(before) == len(after):
        return [
            f"attachment {i + 1} of {len(before)}: {a} -> {b}"
            for i, (a, b) in enumerate(zip(before, after))
            if a != b
        ]
    was, now = Counter(before), Counter(after)
    return [f"sizes {dict(was)} -> {dict(now)}"]


def in_working_set(directory: Path) -> list[Sized]:
    """The sizes `read` recorded for the note a working set came from.

    Empty for a working set written before sizes were recorded: it cannot say,
    and refusing every older working set would refuse ones with no sizes at all.
    """
    try:
        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [Sized(**item) for item in meta.get("sizes", [])]


# ---- what a write asks for, and putting it back ----
#
# Placeholder N in body.html is the N-th image in the note: `read` numbers the
# body's inline images in document order, and on all 23 notes with images the
# body held exactly as many as the database, files never among them. So a
# working set can keep every image's size without saying anything,
# and says a size only to change one: `<img data-notekit="2"
# data-notekit-size="small">`. A link preview has no placeholder and is kept by
# position.

ATTR = "data-notekit-size"
#: What a write can set. Notes offered an image only Small and Large, so
#: Medium is refused until it is measured.
SETTABLE = ("small", "large")

_TOKEN = re.compile(
    r'<img data-notekit="(?P<index>\d+)"(?:\s+data-notekit-size="(?P<size>[^"]*)")?\s*/?>'
    r'|(?P<new><img\b[^>]*\bsrc="data:image/[^"]*"[^>]*>)',
    re.IGNORECASE,
)
_ATTR = re.compile(r'\bdata-notekit-size="([^"]*)"', re.IGNORECASE)


@dataclass
class Wanted:
    """The size each image and link preview should display at after a write.

    `images` follows the written body's images in order, `links` the note's link
    previews in order. `changed` names what the working set changes on purpose.
    """

    images: list[str]
    links: list[str]
    changed: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)

    def needed(self, follows: str) -> bool:
        """Whether a paste, which leaves everything at `follows`, needs finishing."""
        return any(size != follows for size in self.images + self.links)


def annotate(body: str, found: list[Sized], follows: str) -> tuple[str, bool]:
    """Write each image's size on its placeholder when it is not the note's setting.

    Only when body.html holds exactly one placeholder per image in the note, which
    makes placeholder N the N-th image. Returns the body and whether it was done.
    """
    images = [s for s in found if s.kind == "image"]
    if len(decompose.PLACEHOLDER.findall(body)) != len(images):
        return body, False

    def swap(match: re.Match) -> str:
        n = int(match.group(1))
        size = images[n].size if n < len(images) else follows
        if size == follows:
            return f'<img data-notekit="{n}">'
        return f'<img data-notekit="{n}" {ATTR}="{size}">'

    return decompose.PLACEHOLDER.sub(swap, body), True


def wanted(src: Path, before: list[Sized], follows: str) -> Wanted:
    """What the working set at `src` asks each size to be.

    A placeholder carrying a size asks for that size, and a new image may carry
    one too. A placeholder without one asks for the note's setting, in a working
    set `read` marked; in an older one it keeps image N's size, provided the note
    still holds as many images as the working set has media.
    """
    body = (src / "body.html").read_text(encoding="utf-8")
    meta = _json(src / "meta.json")
    marked = bool(meta.get("size_attributes"))
    media = len(_json(src / "attachments.json").get("media", []))
    then = [s for s in before if s.kind == "image"]
    out = Wanted(images=[], links=[s.size for s in before if s.kind == "link-preview"])
    unknown = False
    for match in _TOKEN.finditer(body):
        place = len(out.images) + 1
        if match.group("index") is not None:
            n = int(match.group("index"))
            was = then[n].size if n < len(then) and len(then) == media else None
            asked = match.group("size")
            if asked is not None:
                size = asked.lower()
            elif marked:
                size = follows
            elif was is not None:
                size = was
            else:
                unknown, size = True, follows
            if was is not None and size != was:
                out.changed.append(f"image {place}: {was.capitalize()} -> {size.capitalize()}")
        else:
            attr = _ATTR.search(match.group("new"))
            size = attr.group(1).lower() if attr else follows
            if attr:
                out.changed.append(f"image {place}, new: {size.capitalize()}")
        out.images.append(size)
    for kind, sizes_ in (("image", out.images), ("link preview", out.links)):
        for i, size in enumerate(sizes_):
            if size not in SETTABLE:
                out.refusals.append(
                    f"View As: {kind} {i + 1} would need {size.capitalize()}, and notekit "
                    f"sets only {' and '.join(s.capitalize() for s in SETTABLE)}"
                )
    if unknown and at_risk(before, follows):
        out.refusals.append(
            "View As: this working set was read before notekit marked sizes on its "
            "placeholders, and the note's images have changed since, so which size "
            "goes where is unknown. Read the note again."
        )
    return out


def from_snapshot(directory: Path) -> Wanted | None:
    """What a rollback puts back: the sizes the snapshot recorded, in order."""
    try:
        items = [Sized(**d) for d in json.loads((directory / "sizes.json").read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return None
    return Wanted(images=[s.size for s in items if s.kind == "image"],
                  links=[s.size for s in items if s.kind == "link-preview"])


def targets(
    after: list[Sized], want: Wanted, follows: str
) -> tuple[list[tuple[str, str]], list[str]]:
    """Which attachment to set to which size after the write, matched by order.

    A kind whose count differs from what was asked is not sized at all; when
    anything of that kind was asked to differ from the note's setting, that is a
    problem to report, not a guess.
    """
    out: list[tuple[str, str]] = []
    problems: list[str] = []
    for kind, label, asked in (("image", "image", want.images),
                               ("link-preview", "link preview", want.links)):
        now = [s for s in after if s.kind == kind]
        if len(now) != len(asked):
            if any(size != follows for size in asked):
                problems.append(
                    f"{len(now)} {label}(s) in the note after the write, {len(asked)} "
                    f"expected: no {label} size was set"
                )
            continue
        out += [(s.identifier, size) for s, size in zip(now, asked) if s.size != size]
    return out, problems


def check(after: list[Sized], want: Wanted) -> list[str]:
    """Every size that is not what was asked, from the database."""
    problems = []
    for kind, label, asked in (("image", "image", want.images),
                               ("link-preview", "link preview", want.links)):
        now = [s for s in after if s.kind == kind]
        if len(now) != len(asked):
            continue
        problems += [
            f"{label} {i + 1} displays {s.size.capitalize()}, {size.capitalize()} was asked"
            for i, (s, size) in enumerate(zip(now, asked))
            if s.size != size
        ]
    return problems


def _json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
