"""Lining the body HTML up with the note text, so a tag's `<br>` can be found.

Every shape here was measured on a real note before it was written down: a tag
mid-line, a chip alone on its line, list items ending in a filler `<br>`, the
source newlines between list tags, a PDF that renders as `<br>`, a link preview
that renders as its URL, a line separator the body drops at a link boundary, and
a stray U+FFFC with no attachment behind it. Over the account this was built
against, the alignment holds exactly on all 102 notes that have a body.
"""

from __future__ import annotations

from notekit import bodymap, protobuf
from tests.blob import Att, body_blob, chip, tag

HUB = "11111111-1111-1111-1111-111111111111"
CHIP = "44444444-4444-4444-4444-444444444444"
PDF = "66666666-6666-6666-6666-666666666666"
PNG = "77777777-7777-7777-7777-777777777777"
URL = "88888888-8888-8888-8888-888888888888"
LS = chr(0x2028)


def aligned(body: str, *segments, urls=None) -> bodymap.Alignment:
    blob = body_blob(*segments)
    return bodymap.align(
        body, protobuf.note_text(blob), protobuf.attachment_runs(blob), urls
    )


def spans_text(body: str, result: bodymap.Alignment) -> dict[str, str]:
    return {k: body[a:b] for k, (a, b) in result.spans.items()}


def test_a_tag_mid_line_maps_to_its_br():
    body = "<h1>Hub</h1>\n<div><br></div>\n<div>Type: <br>  </div>\n"
    result = aligned(body, "Hub\n\nType: ", tag(HUB), "  \n")
    assert result.ok, result.failure
    a, b = result.spans[HUB]
    assert body[a:b] == "<br>"
    assert body[:a].endswith("Type: ")


def test_a_chip_alone_on_its_line_is_its_first_br_not_the_filler():
    body = "<div>Top</div>\n<div><br><br></div>\n<div>Type: <br> </div>\n"
    result = aligned(body, "Top\n", chip(CHIP), "\nType: ", tag(HUB), " ")
    assert result.ok, result.failure
    chip_at, _ = result.spans[CHIP]
    tag_at, _ = result.spans[HUB]
    assert chip_at == body.index("<br><br>")
    assert body[:tag_at].endswith("Type: ")


def test_identical_looking_lines_are_told_apart_by_position():
    """A text search for "a line holding one <br>" would find the chip first.

    That is the reason the alignment is line by line and exact.
    """
    body = "<div><br><br></div>\n<div><br><br></div>\n"
    result = aligned(body, chip(CHIP), "\n", tag(HUB))
    assert result.ok, result.failure
    assert result.spans[CHIP][0] < result.spans[HUB][0]
    assert result.spans[HUB][0] == body.rindex("<br><br>")


def test_list_items_with_filler_breaks_and_source_newlines():
    body = (
        "<h1>T</h1>\n<ol>\n<li>one<br></li>\n<ol>\n<li>two<br></li>\n</ol>\n</ol>\n"
        "<div><br> </div>\n"
    )
    result = aligned(body, "T\none\ntwo\n", tag(HUB), " \n")
    assert result.ok, result.failure
    assert result.spans[HUB][0] == body.index("<br> ")


def test_a_file_attachment_renders_as_br_and_is_counted():
    body = "<div>Doc</div>\n<div><br><br></div>\n<div><br> </div>\n"
    result = aligned(
        body, "Doc\n", Att(PDF, "com.apple.paper.doc.pdf"), "\n", tag(HUB), " "
    )
    assert result.ok, result.failure
    assert result.spans[HUB][0] == body.index("<br> ")


def test_an_image_renders_as_img():
    body = '<div>Pic</div>\n<div><img src="data:image/png;base64,AAAA"><br></div>\n<div><br> x</div>\n'
    result = aligned(body, "Pic\n", Att(PNG, "public.png"), "\n", tag(HUB), " x")
    assert result.ok, result.failure
    assert spans_text(body, result) == {HUB: "<br>"}


def test_a_link_preview_renders_as_its_url():
    body = '<div><a href="https://example.com/p">https://example.com/p</a><br></div>\n<div><br></div>\n'
    result = aligned(
        body, Att(URL, "public.url"), "\n", tag(HUB),
        urls={URL: "https://example.com/p"},
    )
    assert result.ok, result.failure
    assert result.spans[HUB][0] == body.rindex("<br>")


def test_a_link_preview_without_its_url_refuses_to_guess():
    body = '<div>https://example.com/p<br></div>\n<div><br></div>\n'
    result = aligned(body, Att(URL, "public.url"), "\n", tag(HUB))
    assert not result.ok


def test_a_line_separator_the_body_dropped_is_ignored():
    body = '<div><a href="https://e.com">training</a>COURSE <br></div>\n'
    result = aligned(body, f"training{LS}COURSE ", tag(HUB))
    assert result.ok, result.failure


def test_a_line_separator_the_body_kept_is_ignored():
    body = f"<div>a{LS}b <br></div>\n"
    result = aligned(body, f"a{LS}b ", tag(HUB))
    assert result.ok, result.failure


def test_a_stray_object_character_renders_as_nothing():
    body = "<div>text.  </div>\n<div><br> </div>\n"
    blob_text = "text.  " + protobuf.OBJECT_REPLACEMENT
    result = aligned(body, blob_text, "\n", tag(HUB), " ")
    assert result.ok, result.failure


def test_entities_and_the_broken_amp_are_unescaped():
    body = "<div>Tom &amp Jerry &lt;3 <br></div>\n"
    result = aligned(body, "Tom & Jerry <3 ", tag(HUB))
    assert result.ok, result.failure


def test_a_line_count_mismatch_places_nothing():
    body = "<div>one</div>\n<div>two</div>\n<div><br></div>\n"
    result = aligned(body, "one\n", tag(HUB))
    assert not result.ok
    assert result.spans == {}
    assert "line(s)" in result.failure


def test_a_line_that_differs_places_nothing():
    body = "<div>Type: <br></div>\n"
    result = aligned(body, "Kind: ", tag(HUB))
    assert not result.ok
    assert result.spans == {}
