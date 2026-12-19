"""The MCP layer must stay thin and must not invent a second set of rules.

These check the properties that matter for safety rather than the plumbing:
mutating tools default to a dry run, refusals come through as refusals rather
than as crashes, and no note body is ever returned.
"""

from __future__ import annotations

import asyncio
import sys

import pytest

# The MCP server is an optional front end; notekit is driven as a CLI. Skip
# rather than fail when the optional dependency is not installed.
mcp_server = pytest.importorskip(
    "notekit.mcp_server", reason="install with uv sync --all-extras"
)


def tools() -> dict:
    return {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}


MUTATING = [
    "notes_edit",
    "notes_append",
    "notes_create",
    "notes_copy",
    "notes_rename",
    "notes_move",
    "notes_trash",
]


def test_every_mutating_tool_defaults_to_a_dry_run():
    registry = tools()
    for name in MUTATING:
        # MCP 2.x exposes this as input_schema; the 1.x name was inputSchema.
        schema = registry[name].input_schema
        apply_field = schema["properties"]["apply"]
        assert apply_field.get("default") is False, name
        assert "apply" not in schema.get("required", []), name


def test_apply_flag_is_only_added_when_asked():
    assert mcp_server._apply_flag(False) == []
    assert mcp_server._apply_flag(True) == ["--apply"]


def _fake_cli(monkeypatch, returncode: int, stdout: str) -> None:
    """Stand in for the CLI."""

    class FakeProc:
        pass

    proc = FakeProc()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = ""
    monkeypatch.setattr(mcp_server.subprocess, "run", lambda *a, **k: proc)


def test_the_server_runs_the_notekit_installed_beside_it():
    assert mcp_server.CLI == [sys.executable, "-m", "notekit.cli"]


def test_refusal_is_reported_not_raised(monkeypatch):
    _fake_cli(monkeypatch, 2, "  REFUSED\n    - holds internal note-links")
    out = mcp_server._run(["edit", "x"])
    assert out.startswith("REFUSED (exit 2)")
    assert "note-links" in out


def test_rollback_is_labelled(monkeypatch):
    _fake_cli(monkeypatch, 3, "regression")
    assert mcp_server._run(["edit", "x"]).startswith("ROLLED BACK (exit 3)")


def test_edit_rejects_an_unknown_path():
    assert "must be" in mcp_server.notes_edit("x", "/tmp/ws", path="magic")


def test_instructions_name_the_invisible_failure():
    text = mcp_server.INSTRUCTIONS
    assert "note-links" in text
    assert "inspect" in text
    assert "apple-notes" in text  # the denied server is called out by name


def test_read_tool_promises_not_to_return_a_body():
    described = tools()["notes_read"].description
    assert "never the note body" in described


def test_edit_passes_size_loss_consent_only_when_given(monkeypatch):
    seen = []
    monkeypatch.setattr(mcp_server, "_run", lambda args: seen.append(args) or "")
    mcp_server.notes_edit("x", "/tmp/ws", path="paste")
    mcp_server.notes_edit("x", "/tmp/ws", path="paste", allow_size_loss=True)
    assert "--allow-size-loss" not in seen[0]
    assert "--allow-size-loss" in seen[1]
