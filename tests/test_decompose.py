"""Round-trip tests against a corpus of real note bodies.

These are the shapes that break naive parsers: unquoted hrefs, multi-megabyte
base64 images, divs exploded by a Notes round trip, and the unterminated `&amp`
entity the body property emits. Captured either side of a destructive edit, so
the corpus holds both the before and the after.

The corpus is not committed, because it is someone's real notes. Point
NOTEKIT_TEST_CORPUS at a directory of note-body HTML files to run these; without
it they skip.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from notekit import decompose as D

#: `Path("")` is `Path(".")`, which is truthy and always exists, so reading the
#: variable straight into a Path made an unset corpus mean "the current working
#: directory". Running pytest from a directory holding unrelated HTML silently
#: adopted those files as the corpus: a generated 80 KB note with no images in it
#: failed `test_placeholder_body_is_far_smaller`, which is a true statement about
#: that file and says nothing about decompose. Keep the None.
_CORPUS_ENV = os.environ.get("NOTEKIT_TEST_CORPUS", "").strip()
CORPUS = pathlib.Path(_CORPUS_ENV).expanduser() if _CORPUS_ENV else None


def corpus_files() -> list[pathlib.Path]:
    if CORPUS is None or not CORPUS.exists():
        return []
    return sorted([*CORPUS.glob("*.html"), *CORPUS.glob("*/*.html")])


def a_large_note() -> pathlib.Path | None:
    """The biggest body in the corpus, whatever it happens to be called."""
    files = corpus_files()
    return max(files, key=lambda p: p.stat().st_size) if files else None


@pytest.mark.parametrize("path", corpus_files(), ids=lambda p: p.name)
def test_roundtrip_is_byte_identical(path):
    html = path.read_text(encoding="utf-8", errors="replace")
    result = D.decompose(html, None)
    assert D.recompose(result.body, result.media) == html


def test_placeholder_body_is_far_smaller():
    """The whole point of decomposing: text edits must not carry image bytes."""
    path = a_large_note()
    if path is None:
        pytest.skip("set NOTEKIT_TEST_CORPUS to run this")
    html = path.read_text(encoding="utf-8", errors="replace")
    result = D.decompose(html, None)
    assert len(result.body) < len(html) / 50


def test_unquoted_href_is_parsed():
    """Notes writes hrefs unquoted. All 71 anchors in RESTORE-1 are."""
    html = '<div><a href=https://example.com/x?y=1&z=2>link</a></div>'
    assert D.links(html) == ["https://example.com/x?y=1&z=2"]


def test_all_three_quoting_forms():
    html = (
        '<a href="https://a.example">a</a>'
        "<a href='https://b.example'>b</a>"
        "<a href=https://c.example>c</a>"
    )
    assert D.links(html) == [
        "https://a.example",
        "https://b.example",
        "https://c.example",
    ]


def test_recompose_refuses_to_silently_drop_an_image():
    """A body referencing media that no longer exists must fail loudly."""
    with pytest.raises(KeyError):
        D.recompose('<img data-notekit="7">', [])


def test_undecodable_base64_is_recorded_not_swallowed():
    html = '<img src="data:image/png;base64,!!!not-base64!!!">'
    result = D.decompose(html, None)
    assert len(result.media) == 1
    assert D.recompose(result.body, result.media) == html


def test_working_set_roundtrip_on_disk(tmp_path):
    """The real path: write a working set, read it back, expect the same bytes."""
    path = a_large_note()
    if path is None:
        pytest.skip("set NOTEKIT_TEST_CORPUS to run this")
    html = path.read_text(encoding="utf-8", errors="replace")
    D.write_working_set(tmp_path, html, {"title": "corpus note"}, [])
    assert D.read_working_set(tmp_path) == html


def test_inventory_does_not_carry_image_payloads(tmp_path):
    """attachments.json must stay small; storing tags verbatim made it 3.6 MB."""
    path = a_large_note()
    if path is None:
        pytest.skip("set NOTEKIT_TEST_CORPUS to run this")
    html = path.read_text(encoding="utf-8", errors="replace")
    D.write_working_set(tmp_path, html, {}, [])
    assert (tmp_path / "attachments.json").stat().st_size < 8 * 1024


def test_edited_body_still_recomposes(tmp_path):
    """An edit to the text must not disturb image restoration."""
    path = a_large_note()
    if path is None:
        pytest.skip("set NOTEKIT_TEST_CORPUS to run this")
    html = path.read_text(encoding="utf-8", errors="replace")
    D.write_working_set(tmp_path, html, {}, [])
    body = (tmp_path / "body.html").read_text(encoding="utf-8")
    # Edit a string that is actually present. Notes splits headings across
    # styling runs, so an idealised `<h1>Title</h1>` will not be there.
    marker = next(
        (line for line in body.splitlines() if "<h1" in line and len(line) < 200),
        None,
    )
    if marker is None:
        pytest.skip("no single-line heading in this corpus file")
    (tmp_path / "body.html").write_text(
        body.replace(marker, marker + "<div>EDITED</div>", 1), encoding="utf-8"
    )
    rebuilt = D.read_working_set(tmp_path)
    assert "<div>EDITED</div>" in rebuilt
    assert rebuilt.count("data:image/") == html.count("data:image/")


def test_non_canonical_base64_survives(tmp_path):
    """A payload that will not re-encode identically is kept verbatim."""
    html = '<img src="data:image/png;base64,QQ==\n">'
    D.write_working_set(tmp_path, html, {}, [])
    assert D.read_working_set(tmp_path) == html
