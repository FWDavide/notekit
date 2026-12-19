"""`show` prints the UUID another note's working set links to this note with.

Adding a note-link means writing `<img data-notekit-link="UUID">` into a working
set, so the target's UUID has to come from somewhere a user can run. It is the
note's ZIDENTIFIER, which the store keeps lowercase and a working set writes
uppercase; `show` prints the working set's form.
"""

from __future__ import annotations

import pytest

from notekit import chips, cli, ids
from notekit.db import Note

STORE_UUID = "62A047C0-0000-0000-0000-000000000000"
NOTE_UUID = "d3681cae-5b1f-4c2a-9e0d-7f6a8b9c0d1e"


class FakeStore:
    def __init__(self, identifier):
        self.identifier = identifier
        self.note = Note(pk=7, title="Weekend", folder_pk=2, trashed=False,
                         created=None, modified=None)

    def __call__(self, *a, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def note_by_pk(self, pk):
        return self.note if pk == self.note.pk else None

    def note_identifier(self, pk):
        return self.identifier if pk == self.note.pk else None

    def folders(self):
        return {}

    def folder_path(self, folders, pk):
        return "Sandbox"


def show(monkeypatch, capsys, identifier):
    monkeypatch.setattr(cli, "Store", FakeStore(identifier))
    monkeypatch.setattr(ids, "resolve", lambda s, q: ids.NoteRef(pk=7, store_uuid=STORE_UUID))
    assert cli.main(["show", "Weekend"]) == 0
    lines = capsys.readouterr().out.splitlines()
    return {line.split()[0]: line.split(None, 1)[1] for line in lines if line.strip()}


def test_show_prints_the_uuid_a_note_link_takes(monkeypatch, capsys):
    fields = show(monkeypatch, capsys, NOTE_UUID)
    assert fields["uuid"] == NOTE_UUID.upper()
    placeholder = f'<img data-notekit-link="{fields["uuid"]}" alt="Weekend">'
    assert chips.placeholders_in(placeholder) == [NOTE_UUID.upper()]


@pytest.mark.parametrize("identifier", [None, ""])
def test_show_without_a_uuid_says_so(monkeypatch, capsys, identifier):
    assert show(monkeypatch, capsys, identifier)["uuid"] == "-"
