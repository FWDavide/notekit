"""notekit finds its helpers in a clone, an install, or a folder named for it."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

from notekit import helpers


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_the_override_folder_comes_first(tmp_path, monkeypatch):
    mine = executable(tmp_path / "mine" / "notekit-native")
    executable(tmp_path / "venv" / "bin" / "notekit-native")
    monkeypatch.setenv("NOTEKIT_HELPERS", str(mine.parent))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    assert helpers.find("notekit-native") == mine


def test_an_install_finds_them_beside_its_python(tmp_path, monkeypatch):
    installed = executable(tmp_path / "libexec" / "bin" / "notekit-bridge")
    monkeypatch.delenv("NOTEKIT_HELPERS", raising=False)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "libexec"))
    assert helpers.find("notekit-bridge") == installed


def test_with_none_found_it_names_where_a_clone_builds_them(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTEKIT_HELPERS", raising=False)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(helpers, "SOURCE", tmp_path / "nowhere")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert helpers.find("notekit-native") == tmp_path / "nowhere" / "notekit-native"
    assert "swift build" in helpers.missing("notekit-native")


def test_a_file_that_is_not_executable_is_passed_over(tmp_path, monkeypatch):
    plain = tmp_path / "mine" / "notekit-native"
    plain.parent.mkdir()
    plain.write_text("")
    monkeypatch.setenv("NOTEKIT_HELPERS", str(plain.parent))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "empty"))
    assert helpers.find("notekit-native") != plain


def test_version_is_printed():
    out = subprocess.run(
        [sys.executable, "-m", "notekit.cli", "--version"],
        capture_output=True, text=True, env={**os.environ},
    )
    assert out.stdout.startswith("notekit ")
