"""The paste bridge waits while Notes' editor still shows a marker the
database no longer holds."""

from __future__ import annotations

import json
import subprocess

import pytest

from notekit import write_paste as wpaste

pytestmark = pytest.mark.skipif(not wpaste.bridge_available(), reason="bridge not built")


def stale(tmp_path, on_screen: str, expected: str) -> list[str]:
    (tmp_path / "screen.txt").write_text(on_screen, encoding="utf-8")
    (tmp_path / "expect.txt").write_text(expected, encoding="utf-8")
    out = subprocess.run([str(wpaste.BRIDGE), "stale-markers", "--on-screen",
                          str(tmp_path / "screen.txt"), "--expect-text",
                          str(tmp_path / "expect.txt")], capture_output=True, text=True)
    return json.loads(out.stdout)["stale"]


def test_a_marker_the_database_replaced_is_stale(tmp_path):
    assert stale(tmp_path, "T\nafter the image QZRCEGQZ00ZQ\n",
                 "T\nafter the image \ufffc\n") == ["QZRCEGQZ00ZQ"]


def test_a_marker_still_in_the_database_is_not(tmp_path):
    assert stale(tmp_path, "T\nsee QZABCDEF01ZQ\n", "T\nsee QZABCDEF01ZQ\n") == []


def test_an_editor_that_caught_up_has_none(tmp_path):
    assert stale(tmp_path, "T\nafter the image \ufffc\n", "T\nafter the image \ufffc\n") == []
