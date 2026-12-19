"""A paste write that would lose a View As size: put back natively, or refused.

Sizes live on the attachment rows, and a paste recreates every attachment
without one, so an image set to Small comes back at the note's setting.
An edit puts the sizes back natively by default, the way it
does tags; with `--finish ui`, which cannot set them yet, and for a create, it
refuses before the conversion, the snapshot or the paste, unless
`--allow-size-loss` accepts the loss. These run against the fake store and
tripwires of test_tag_refusals.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from notekit import cli
from notekit import write_paste as wpaste
from tests.blob import body_blob, image, image_row, tag
from tests.test_tag_refusals import (  # noqa: F401
    HUB,
    Tripwire,
    entry,
    harness,
    run,
    working_set,
)

IMG = "EEEEEEEE-0000-0000-0000-00000000000E"
CONVERTED = {"length": 10, "attachments": 1, "attachments_with_bytes": 1,
             "links": 0, "table_cells": 0}


@pytest.fixture
def pictured(harness, monkeypatch, tmp_path):  # noqa: F811
    """The harness's note, untagged, with one image set to Small."""
    store = cli.Store
    store.note = replace(store.note, attachments=[image_row(20, 7, IMG, "small")])
    store.blob = body_blob("Hub\nLook: ", image(IMG))
    ws = working_set(tmp_path / "pic", '<div><h1>Hub</h1></div><div>Look: <img data-notekit="0"></div>', [])
    (ws / "attachments.json").write_text(
        json.dumps({"media": [{"index": 0, "mime": "png", "filename": "00.png",
                               "tag_template": '<img src="data:image/png;base64,@@">',
                               "byte_length": 1, "decoded": True,
                               "exact_reencode": True}],
                    "inventory": []}),
        encoding="utf-8",
    )
    (ws / "media").mkdir()
    (ws / "media" / "00.png").write_bytes(b"\x89")
    return ws


def test_a_paste_edit_with_a_size_to_keep_goes_native(pictured, monkeypatch, capsys):
    monkeypatch.setattr(wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    code, out = run(capsys, "edit", "p7", "--from", str(pictured), "--path", "paste")
    assert code == 0
    assert "then the View As sizes are written natively" in out
    assert "set after the paste: 1 image(s) Small" in out


def test_finish_ui_with_a_size_to_keep_refuses_before_converting(pictured, capsys):
    code, out = run(capsys, "edit", "p7", "--from", str(pictured), "--path", "paste",
                    "--finish", "ui", "--apply")
    assert code == 2
    assert "1 image(s) would need setting" in out
    assert "--allow-size-loss" in out
    assert "Nothing was written" in out


def test_allowing_the_loss_goes_on_to_the_snapshot(pictured, monkeypatch):
    monkeypatch.setattr(wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    with pytest.raises(Tripwire, match="snapshot.take"):
        cli.main(["edit", "p7", "--from", str(pictured), "--path", "paste", "--apply",
                  "--allow-size-loss"])


def test_a_large_image_is_no_reason_to_refuse(pictured, monkeypatch):
    store = cli.Store
    store.note = replace(store.note, attachments=[image_row(20, 7, IMG, "large")])
    monkeypatch.setattr(wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    with pytest.raises(Tripwire, match="snapshot.take"):
        cli.main(["edit", "p7", "--from", str(pictured), "--path", "paste", "--apply"])


def test_a_tagged_paste_edit_typed_back_refuses_on_sizes(harness, monkeypatch, capsys,  # noqa: F811
                                                         tmp_path):
    monkeypatch.setenv("NOTEKIT_TAG_TYPING", "1")
    store = cli.Store
    store.note = replace(store.note, attachments=store.note.attachments
                         + [image_row(20, 7, IMG, "small")])
    store.blob = body_blob("Hub\nType: ", tag(HUB), "  and ", image(IMG))
    ws = working_set(tmp_path / "tagpic",
                     '<div><h1>Hub</h1></div><div>Type: <img data-notekit-tag="#hub">  and '
                     '<img data-notekit="0"></div>', [entry("#hub", HUB, 10)])
    (ws / "attachments.json").write_text(json.dumps(
        {"media": [{"index": 0, "mime": "png", "filename": "00.png", "byte_length": 1,
                    "tag_template": '<img src="data:image/png;base64,\u0000NOTEKIT_B64\u0000">',
                    "decoded": True, "exact_reencode": True}],
         "inventory": [entry("#hub", HUB, 10)]}), encoding="utf-8")
    (ws / "media").mkdir()
    (ws / "media" / "00.png").write_bytes(b"\x89")
    code, out = run(capsys, "edit", "p7", "--from", str(ws), "--path", "paste",
                    "--finish", "ui", "--apply")
    assert code == 2
    assert "1 image(s) would need setting" in out


def test_create_from_a_working_set_with_sizes_refuses(harness, capsys, tmp_path):  # noqa: F811
    ws = working_set(tmp_path / "src", "<div>Pics</div>", [])
    (ws / "meta.json").write_text(json.dumps({"sizes": [
        {"position": 5, "identifier": IMG, "kind": "image", "uti": "public.png",
         "size": "medium"}]}), encoding="utf-8")
    code, out = run(capsys, "create", "--folder", "Sandbox", "--from", str(ws),
                    "--path", "paste", "--apply")
    assert code == 2
    assert "the note this working set came from has 1 image Medium" in out
    assert "Nothing was created" in out


def test_create_from_an_older_working_set_is_not_refused_on_sizes(harness, tmp_path):  # noqa: F811
    """Written before sizes were recorded: it cannot say, so it does not refuse."""
    ws = working_set(tmp_path / "old", "<div>Pics</div>", [])
    with pytest.raises(Tripwire, match="conversion"):
        cli.main(["create", "--folder", "Sandbox", "--from", str(ws), "--path", "paste",
                  "--apply"])


def test_a_note_set_to_small_is_no_reason_to_refuse(pictured, monkeypatch):
    """The note's setting survives the paste, so its images stay Small."""
    store = cli.Store
    store.note = replace(store.note, attachments=[image_row(20, 7, IMG)],
                         attachment_view="small")
    monkeypatch.setattr(wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    with pytest.raises(Tripwire, match="snapshot.take"):
        cli.main(["edit", "p7", "--from", str(pictured), "--path", "paste", "--apply"])


def test_an_explicit_large_on_a_note_set_to_small_is_put_back(pictured, monkeypatch, capsys):
    """Measured live: a paste brought it back Small, and nothing refused."""
    store = cli.Store
    store.note = replace(store.note, attachments=[image_row(20, 7, IMG, "large")],
                         attachment_view="small")
    monkeypatch.setattr(wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    code, out = run(capsys, "edit", "p7", "--from", str(pictured), "--path", "paste")
    assert code == 0
    assert "1 image(s) Large; the rest at the note's setting, Small" in out


def test_allowing_the_loss_skips_the_native_finish(pictured, monkeypatch):
    monkeypatch.setattr(wpaste, "convert_html_string", lambda html, scratch: CONVERTED)
    with pytest.raises(Tripwire, match="snapshot.take"):
        cli.main(["edit", "p7", "--from", str(pictured), "--path", "paste", "--apply",
                  "--allow-size-loss"])
