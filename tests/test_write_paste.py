"""Rollback has to restore links, the same as the forward path does.

It did not. `rollback` read the snapshot's `body.html` and pasted it straight
back, and that body carries no links at all, because it came through the same
lossy AppleScript channel `prepare_body` exists to compensate for. So undoing a
regression stripped every hyperlink in the note: 80 of them on the reference
note. The recovery path was lossier than the failure it recovered from.

Nothing caught it. `Oracle` has no field counting hyperlinks, so `regressions()`
cannot see link loss, and the forward path's protection is a pre-flight refusal
that a rollback never reaches. The absent assertion is the one below.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from notekit import snapshot, write_paste
from notekit.protobuf import Link
from notekit.reconstruct import EXISTING_ANCHOR


def make_snapshot(tmp_path: Path, body: str, text: str, links: list[Link]) -> Path:
    """A snapshot directory in the shape `snapshot.take` writes."""
    out = tmp_path / "20260830-120000-p1-edit"
    out.mkdir()
    (out / "body.html").write_text(body, encoding="utf-8")
    (out / "note-text.txt").write_text(text, encoding="utf-8")
    (out / "links.json").write_text(
        json.dumps([asdict(link) for link in links]), encoding="utf-8"
    )
    (out / "meta.json").write_text(json.dumps({"id": "x", "pk": 1}), encoding="utf-8")
    return out


def anchors(html: str) -> int:
    return len(EXISTING_ANCHOR.findall(html))


def test_the_snapshot_body_starts_with_no_links_at_all():
    """The premise. If this ever fails the rest of the file is testing nothing."""
    body = "<div>see https://example.com/a for details</div>"
    assert anchors(body) == 0


def test_rollback_body_carries_the_links_the_snapshot_recorded(tmp_path):
    text = "see https://example.com/a for details"
    body = "<div>see https://example.com/a for details</div>"
    snap = make_snapshot(
        tmp_path, body, text, [Link(start=4, length=23, url="https://example.com/a")]
    )

    restored, missed = write_paste.restored_snapshot_body(snap)

    assert missed == []
    assert anchors(restored) == 1
    assert 'href="https://example.com/a"' in restored


def test_every_link_survives_a_rollback_of_a_link_heavy_body(tmp_path):
    urls = [f"https://example.com/{n}" for n in range(20)]
    text = "\n".join(urls)
    body = "".join(f"<div>{u}</div>" for u in urls)
    links, cursor = [], 0
    for u in urls:
        links.append(Link(start=cursor, length=len(u), url=u))
        cursor += len(u) + 1

    restored, missed = write_paste.restored_snapshot_body(snap := make_snapshot(
        tmp_path, body, text, links
    ))
    assert snap.exists()
    assert missed == []
    assert anchors(restored) == 20


def test_a_link_that_cannot_be_located_is_reported_not_dropped(tmp_path):
    """A rollback must never refuse, but it must never lie either.

    Refusing would leave the note in the regressed state the rollback exists to
    escape, so the missed links come back as a return value for the caller to
    report rather than as an exception.
    """
    text = "this text mentions a link that the body does not contain"
    body = "<div>a completely different body</div>"
    snap = make_snapshot(
        tmp_path, body, text, [Link(start=0, length=9, url="https://example.com/a")]
    )

    restored, missed = write_paste.restored_snapshot_body(snap)

    assert len(missed) == 1
    assert missed[0].url == "https://example.com/a"
    assert restored == body


def test_a_snapshot_of_a_bodyless_note_restores_cleanly(tmp_path):
    """`take` writes neither file when the note has no body blob.

    Such a note has no links either, so this is a no-op rather than an error.
    Crashing here would turn a rollback into a manual recovery.
    """
    out = tmp_path / "20260830-120000-p2-edit"
    out.mkdir()
    (out / "body.html").write_text("<div></div>", encoding="utf-8")
    (out / "meta.json").write_text(json.dumps({"id": "x", "pk": 2}), encoding="utf-8")

    assert snapshot.load_links(out) == ([], "")
    restored, missed = write_paste.restored_snapshot_body(out)
    assert restored == "<div></div>"
    assert missed == []


def test_load_links_round_trips_what_take_writes(tmp_path):
    links = [
        Link(start=0, length=5, url="https://a.example"),
        Link(start=10, length=7, url="https://b.example"),
    ]
    snap = make_snapshot(tmp_path, "<div>x</div>", "text", links)
    loaded, text = snapshot.load_links(snap)
    assert loaded == links
    assert text == "text"


# ---- the headless rollback, and runs of spaces on every write ----------------


def test_the_headless_rollback_puts_the_links_back(tmp_path, monkeypatch):
    """It once wrote the snapshot body as read, deleting every hyperlink."""
    from notekit import write_headless

    text = "see https://example.com/a for  details"
    body = "<div>see https://example.com/a for  details</div>"
    snap = make_snapshot(
        tmp_path, body, text, [Link(start=4, length=23, url="https://example.com/a")]
    )
    sent = {}
    monkeypatch.setattr(write_headless, "apply_write",
                        lambda note_id, html, scratch: sent.update(html=html))
    missed = write_headless.rollback("x", snap, tmp_path / "w.html")
    assert missed == []
    assert anchors(sent["html"]) == 1
    assert "pre-wrap" in sent["html"], "the run of two spaces is kept"


def test_the_paste_rollback_keeps_runs_of_spaces(tmp_path):
    snap = make_snapshot(tmp_path, "<div>Type:  plain</div>", "Type:  plain", [])
    restored, _ = write_paste.restored_snapshot_body(snap)
    assert "pre-wrap" in restored


def test_keeping_runs_of_spaces_twice_changes_nothing():
    """Every body write wraps the runs, and a tagged write wraps once more."""
    from notekit.reconstruct import keep_space_runs

    for body in ("<div>a  b   c</div>", "<div><span>plain </span><span> line</span></div>",
                 "<div>end  </div>"):
        once = keep_space_runs(body)
        assert keep_space_runs(once) == once
