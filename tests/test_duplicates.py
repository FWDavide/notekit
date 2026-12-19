"""Duplicate detection, and the two ways a naive version gets it wrong.

The first is the reason this module exists: Apple Notes duplicates a note under
the same title with the same modification date, so nothing about the copy says
"copy" and a name search for one finds nothing.

The second is the reason it cannot simply group on the body hash: the four
genuinely empty notes in a real account all hash to the sha of the empty string
and would be reported as one large duplicate group.
"""

from __future__ import annotations

from notekit.duplicates import EMPTY_SHA, Candidate, find


def note(pk, title, sha, *, length=100, att=0, images=0, links=0, folder="F"):
    return Candidate(
        pk=pk,
        title=title,
        folder=folder,
        text_sha256=sha,
        text_length=length,
        attachments=att,
        images=images,
        note_links=links,
    )


def test_a_ui_duplicate_is_found_despite_sharing_its_title():
    report = find([
        note(1071, "Weekend", "ab95", length=23137, att=32, images=7, links=4),
        note(6146, "Weekend", "ab95", length=23137, att=31, images=7, links=4),
        note(9, "Something else", "ffff"),
    ])
    assert len(report.identical) == 1
    group = report.identical[0]
    assert [n.pk for n in group.notes] == [1071, 6146]
    assert group.oldest.pk == 1071
    assert [n.pk for n in group.extras] == [6146]
    assert report.total_extra_notes == 1
    # The copy dropped one unanchored attachment row, which is a leftover and
    # not content, so the profiles differ while the text is identical.
    assert group.identical_attachments is False


def test_empty_notes_are_not_a_duplicate_group():
    report = find([
        note(1, "a", EMPTY_SHA, length=0),
        note(2, "b", EMPTY_SHA, length=0),
        note(3, "c", EMPTY_SHA, length=0),
        note(4, "d", EMPTY_SHA, length=0),
    ])
    assert report.identical == []
    assert [c.pk for c in report.empty] == [1, 2, 3, 4]
    assert not report


def test_a_zero_length_note_counts_as_empty_whatever_its_hash():
    report = find([note(1, "a", "abcd", length=0), note(2, "b", "abcd", length=0)])
    assert report.identical == []
    assert len(report.empty) == 2


def test_same_title_different_body_is_a_collision_not_a_duplicate():
    report = find([note(1, "Inbox", "aaaa"), note(2, "Inbox", "bbbb")])
    assert report.identical == []
    assert len(report.title_collisions) == 1
    assert report.title_collisions[0].key == "Inbox"


def test_an_identical_group_is_not_repeated_as_a_title_collision():
    report = find([note(1, "Weekend", "ab95"), note(2, "Weekend", "ab95")])
    assert len(report.identical) == 1
    assert report.title_collisions == []


def test_a_mixed_title_group_is_reported_as_both():
    """Two copies of one note plus a third note that merely shares the title."""
    report = find([
        note(1, "Notes", "aaaa"),
        note(2, "Notes", "aaaa"),
        note(3, "Notes", "bbbb"),
    ])
    assert [n.pk for n in report.identical[0].notes] == [1, 2]
    assert len(report.title_collisions) == 1
    assert [n.pk for n in report.title_collisions[0].notes] == [1, 2, 3]


def test_identical_content_under_different_titles_still_counts():
    report = find([note(1, "One", "aaaa"), note(2, "Two", "aaaa")])
    assert len(report.identical) == 1
    assert report.title_collisions == []


def test_untitled_notes_do_not_collide_on_an_empty_title():
    report = find([note(1, None, "aaaa"), note(2, "", "bbbb"), note(3, "  ", "cccc")])
    assert report.title_collisions == []


def test_a_clean_account_reports_nothing():
    report = find([note(1, "a", "aaaa"), note(2, "b", "bbbb")])
    assert not report
    assert report.total_extra_notes == 0


def test_groups_are_ordered_largest_first():
    report = find([
        note(1, "x", "aaaa"), note(2, "y", "aaaa"),
        note(3, "p", "bbbb"), note(4, "q", "bbbb"), note(5, "r", "bbbb"),
    ])
    assert [len(g.notes) for g in report.identical] == [3, 2]
