"""An attachment's View As size, decoded the way NotesShared decodes it.

The register bytes alone mislead: stored 2 looks like the enum's 2, Medium, and
is in fact zigzag-encoded 1, Small. Notes' own getter settled it, on a copy
of a real store, and these cases pin what it found.
"""

from __future__ import annotations

import json

import pytest

from notekit import protobuf
from tests.blob import view_size_register


@pytest.mark.parametrize(
    "stored, size",
    [(0, "large"), (2, "small"), (4, "medium"), (6, "size 3"), (1, "size -1")],
)
def test_the_stored_size_is_zigzag_encoded(stored, size):
    assert protobuf.view_size(view_size_register(stored)) == size


def test_the_bytes_measured_on_this_account_decode_as_notes_reads_them():
    """Two registers copied from the store: an image and a paper document."""
    assert protobuf.view_size(bytes.fromhex("093d47f8695192c74112020802")) == "small"
    assert protobuf.view_size(bytes.fromhex("09b8ea70e4e7e7c64112020804")) == "medium"


@pytest.mark.parametrize("register", [None, b"", b"\x09\x00\x00"])
def test_no_register_means_no_size_of_its_own(register):
    """It then displays at its note's setting, which may be Small."""
    assert protobuf.view_size(register) is None


@pytest.mark.parametrize("view_type, size", [(None, "large"), (0, "large"), (1, "small"),
                                             (5, "size 5")])
def test_the_note_setting_is_what_set_all_wrote(view_type, size):
    assert protobuf.note_view_size(view_type) == size


# ---- where the sizes are, and what the oracle sees ----------------------

from notekit import oracle, sizes  # noqa: E402
from notekit.db import Note  # noqa: E402
from tests.blob import body_blob, image, image_row  # noqa: E402

A = "AAAAAAAA-0000-0000-0000-00000000000A"
B = "BBBBBBBB-0000-0000-0000-00000000000B"
C = "CCCCCCCC-0000-0000-0000-00000000000C"
GONE = "DDDDDDDD-0000-0000-0000-00000000000D"


def _note(*rows, view: str = "large") -> Note:
    return Note(pk=1, title="Pics", folder_pk=2, trashed=False, created=None,
                modified=None, attachments=list(rows), attachment_view=view)


def test_sizes_are_listed_in_text_order_not_row_order():
    note = _note(image_row(12, 1, C, "small"), image_row(10, 1, A, "large"),
                 image_row(11, 1, B, "medium"))
    blob = body_blob("Pics\n", image(A), "\n", image(B), "\n", image(C))
    found = sizes.located(note, blob)
    assert [s.size for s in found] == ["large", "medium", "small"]
    assert [s.position for s in found] == [5, 7, 9]
    assert sizes.phrase(sizes.at_risk(found)) == "1 image Medium and 1 image Small"


def test_a_row_without_an_anchor_is_not_counted():
    """Rows outlive their anchors; a leftover's size is not content."""
    note = _note(image_row(10, 1, A, "small"), image_row(11, 1, GONE, "small"))
    found = sizes.located(note, body_blob("Pics\n", image(A)))
    assert [s.identifier for s in found] == [A]


def test_link_previews_are_in_scope_and_their_kind_is_named():
    preview = image_row(10, 1, A, "small", uti="public.url")
    found = sizes.located(_note(preview), body_blob("Pics\n", image(A, "public.url")))
    assert found[0].kind == "link-preview"
    assert sizes.phrase(found) == "1 link preview Small"


def test_the_oracle_records_sizes_and_never_calls_a_change_loss():
    class Fake:
        def __init__(self, blob):
            self.blob = blob

        def body_blob(self, pk):
            return self.blob

    blob = body_blob("Pics\n", image(A), image(B))
    before = oracle.measure(Fake(blob), _note(image_row(10, 1, A, "small"),
                                              image_row(11, 1, B)))
    after = oracle.measure(Fake(blob), _note(image_row(10, 1, A), image_row(11, 1, B)))
    assert before.view_sizes == ["small", "large"]
    assert after.view_sizes == ["large", "large"]
    assert before.regressions(after) == []
    assert sizes.changes(before.view_sizes, after.view_sizes) == [
        "attachment 1 of 2: small -> large"
    ]


def test_an_oracle_saved_before_sizes_existed_still_loads():
    old = oracle.Oracle(note_pk=1, title="t", folder_pk=2, trashed=False,
                        text_sha256="x", text_length=1, anchors=0, attachments=0,
                        images=0, url_previews=0, tables=0, note_links=0)
    assert old.view_sizes == []


# ---- the note's setting, which Set All writes -----------------------


def test_an_image_without_a_size_of_its_own_displays_at_the_notes_setting():
    found = sizes.located(_note(image_row(10, 1, A), view="small"),
                          body_blob("Pics\n", image(A)))
    assert (found[0].size, found[0].own) == ("small", None)


def test_a_note_set_to_small_loses_nothing_to_a_paste_edit():
    """The setting is on the note row and survives the paste."""
    found = sizes.located(_note(image_row(10, 1, A), image_row(11, 1, B), view="small"),
                          body_blob("Pics\n", image(A), image(B)))
    assert sizes.at_risk(found, "small") == []
    assert sizes.summary(found, "small") == "the note is set to Small"
    # A new note starts Large, so a create from it would change both.
    assert sizes.phrase(sizes.at_risk(found)) == "2 images Small"


def test_an_explicit_large_on_a_note_set_to_small_is_at_risk():
    """After the paste it has no size of its own and displays Small."""
    found = sizes.located(_note(image_row(10, 1, A), image_row(11, 1, B, "large"),
                                view="small"),
                          body_blob("Pics\n", image(A), image(B)))
    assert [s.size for s in found] == ["small", "large"]
    assert sizes.phrase(sizes.at_risk(found, "small")) == "1 image Large"
    assert sizes.summary(found, "small") == ("the note is set to Small; "
                                             "set apart from it: 1 image Large")
    assert "the note's setting, Small" in sizes.refusal(found, "small")


def test_a_working_set_from_before_own_sizes_still_loads(tmp_path):
    (tmp_path / "meta.json").write_text(json.dumps({"sizes": [
        {"position": 5, "identifier": A, "kind": "image", "uti": "public.png",
         "size": "small"}]}), encoding="utf-8")
    assert sizes.in_working_set(tmp_path)[0].own is None


# ---- what a write asks for, and putting it back (step 2) ------------------

from notekit import decompose  # noqa: E402


def _ws(tmp_path, body: str, media: int, marked: bool):
    (tmp_path / "body.html").write_text(body, encoding="utf-8")
    (tmp_path / "attachments.json").write_text(
        json.dumps({"media": [{"index": i} for i in range(media)], "inventory": []}),
        encoding="utf-8")
    (tmp_path / "meta.json").write_text(
        json.dumps({"size_attributes": True} if marked else {}), encoding="utf-8")
    return tmp_path


def _found(*sizes_, view="large", kind="image"):
    ids_ = [A, B, C]
    return [sizes.Sized(position=i, identifier=ids_[i], kind=kind, uti="public.png",
                        size=s, own=None if s == view else s) for i, s in enumerate(sizes_)]


def test_read_marks_only_the_sizes_that_differ_from_the_note():
    body = '<div><img data-notekit="0"></div><div><img data-notekit="1"></div>'
    out, done = sizes.annotate(body, _found("small", "large"), "large")
    assert done
    assert out == ('<div><img data-notekit="0" data-notekit-size="small"></div>'
                   '<div><img data-notekit="1"></div>')


def test_read_marks_nothing_when_the_counts_disagree():
    body = '<div><img data-notekit="0"></div>'
    assert sizes.annotate(body, _found("small", "large"), "large") == (body, False)


def test_a_marked_working_set_says_each_size(tmp_path):
    ws = _ws(tmp_path, '<img data-notekit="0" data-notekit-size="small"><img data-notekit="1">'
             '<img data-notekit="2" data-notekit-size="large">', 3, marked=True)
    want = sizes.wanted(ws, _found("small", "small", "small"), "large")
    assert want.images == ["small", "large", "large"]
    assert want.changed == ["image 2: Small -> Large", "image 3: Small -> Large"]
    assert want.refusals == []
    assert want.needed("large")


def test_a_new_image_can_ask_for_a_size(tmp_path):
    ws = _ws(tmp_path, '<img data-notekit="0"><img src="data:image/png;base64,AA" '
             'data-notekit-size="small">', 1, marked=True)
    want = sizes.wanted(ws, _found("large"), "large")
    assert want.images == ["large", "small"]
    assert want.changed == ["image 2, new: Small"]


def test_an_older_working_set_keeps_image_n_size(tmp_path):
    ws = _ws(tmp_path, '<img data-notekit="1"><img data-notekit="0">', 2, marked=False)
    want = sizes.wanted(ws, _found("small", "large"), "large")
    assert want.images == ["large", "small"]
    assert want.refusals == []


def test_an_older_working_set_of_a_changed_note_refuses(tmp_path):
    ws = _ws(tmp_path, '<img data-notekit="0">', 1, marked=False)
    want = sizes.wanted(ws, _found("small", "large"), "large")
    assert "Read the note again" in want.refusals[0]


def test_medium_is_refused(tmp_path):
    ws = _ws(tmp_path, '<img data-notekit="0" data-notekit-size="medium">', 1, marked=True)
    want = sizes.wanted(ws, _found("large"), "large")
    assert "sets only Small and Large" in want.refusals[0]


def test_nothing_is_needed_when_everything_follows_the_note(tmp_path):
    ws = _ws(tmp_path, '<img data-notekit="0"><img data-notekit="1">', 2, marked=True)
    assert not sizes.wanted(ws, _found("small", "small", view="small"), "small").needed("small")


def test_after_the_paste_only_the_differing_images_are_set():
    want = sizes.Wanted(images=["small", "large", "small"], links=[])
    after = _found("large", "large", "large")
    assert sizes.targets(after, want, "large") == ([(A, "small"), (C, "small")], [])


def test_a_changed_image_count_sets_nothing_and_says_so():
    want = sizes.Wanted(images=["small", "large", "small"], links=[])
    found, problems = sizes.targets(_found("large", "large"), want, "large")
    assert found == []
    assert problems == ["2 image(s) in the note after the write, 3 expected: no image size was set"]


def test_link_previews_are_kept_by_position():
    want = sizes.Wanted(images=[], links=["small", "large"])
    after = _found("large", "large", kind="link-preview")
    assert sizes.targets(after, want, "large") == ([(A, "small")], [])


def test_the_check_names_every_size_not_as_asked():
    want = sizes.Wanted(images=["small", "large"], links=[])
    assert sizes.check(_found("small", "small"), want) == [
        "image 2 displays Small, Large was asked"]


def test_a_rollback_asks_for_what_the_snapshot_recorded(tmp_path):
    from dataclasses import asdict

    (tmp_path / "sizes.json").write_text(json.dumps(
        [asdict(s) for s in _found("small", "large")]), encoding="utf-8")
    want = sizes.from_snapshot(tmp_path)
    assert (want.images, want.links) == (["small", "large"], [])
    assert sizes.from_snapshot(tmp_path / "missing") is None


def test_recomposing_drops_the_size_and_restores_the_image():
    media = [decompose.Media(index=0, mime="png", filename="00.png",
                             tag_template=f'<img src="data:image/png;base64,{decompose.PAYLOAD_MARKER}">',
                             payload="AAAA")]
    body = '<div><img data-notekit="0" data-notekit-size="small"></div>'
    assert decompose.recompose(body, media) == '<div><img src="data:image/png;base64,AAAA"></div>'
