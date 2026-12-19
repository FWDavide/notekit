"""A paste that only asks for a View As size still counts as landed.

A live sandbox run once set one image Small and nothing else. The
paste landed, but its text and its number of attachments were as before, so the
settle wait saw no change, gave up after 20 seconds, and the edit stopped with
exit 4 before closing Notes for the native step. A paste makes every attachment
anew, so a change of identifiers is the write landing.
"""

from __future__ import annotations

from types import SimpleNamespace

from notekit import snapshot
from tests.blob import body_blob, image

OLD = "AAAAAAAA-0000-0000-0000-000000000001"
NEW = "BBBBBBBB-0000-0000-0000-000000000002"


class FakeStore:
    def __init__(self, blob: bytes):
        self.blob = blob

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def note_by_pk(self, pk):
        return SimpleNamespace(pk=pk)

    def body_blob(self, pk):
        return self.blob


def settle(monkeypatch, now: bytes, attachments):
    # The text and the number of attachments never change: only identifiers.
    before = SimpleNamespace(text_sha256="same", anchors=1)
    monkeypatch.setattr(snapshot, "Store", lambda: FakeStore(now))
    monkeypatch.setattr(snapshot, "measure", lambda store, note: before)
    monkeypatch.setattr(snapshot.time, "sleep", lambda s: None)
    return snapshot.wait_for_settle(7, before, timeout=0.05, attachments=attachments)


def test_renewed_attachments_count_as_the_paste_landing(monkeypatch):
    _, settled = settle(monkeypatch, body_blob("x\n", image(NEW), "\n"), (OLD,))
    assert settled


def test_the_same_attachments_are_not_a_landing(monkeypatch):
    _, settled = settle(monkeypatch, body_blob("x\n", image(OLD), "\n"), (OLD,))
    assert not settled


def test_without_identifiers_only_text_and_count_are_watched(monkeypatch):
    _, settled = settle(monkeypatch, body_blob("x\n", image(NEW), "\n"), None)
    assert not settled


def test_attachment_ids_reads_the_body_in_text_order(monkeypatch):
    blob = body_blob("a\n", image(OLD), "\nb\n", image(NEW), "\n")
    monkeypatch.setattr(snapshot, "Store", lambda: FakeStore(blob))
    assert snapshot.attachment_ids(7) == (OLD, NEW)
