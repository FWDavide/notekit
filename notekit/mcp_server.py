"""MCP server for notekit. Not registered by default.

notekit is driven as a CLI, through a skill and Bash, the same way the basecamp
CLI is. This server works and is tested, but registering it costs about 1,700
tokens of context in every session, including the majority that never touch Apple
Notes, against about 70 for a skill description line. The CLI is the single
implementation either way, so this only added a second front door.

Kept for a client that cannot run a local binary. Install the `mcp` extra
and register the `notekit-mcp` command with the client; README.md has the
snippet. Nothing registers it on its own.

Deliberately thin. Every tool shells out to the same CLI a human would run, so
there is exactly one implementation of the rules and one place they can be got
wrong. Nothing here talks to Apple Notes directly, and nothing here can bypass a
refusal, because the refusals live below this layer.

Two properties worth keeping if this is ever extended:

  * **Mutating tools default to a dry run.** `apply` must be passed explicitly,
    and the dry run prints exactly what would happen. This is the same contract
    the CLI has, not a second one invented here.
  * **No note body is ever returned.** `notes_read` writes a working set to disk
    and returns the paths and a summary. Returning a body would reintroduce the
    problem this project started with: one note in this account serialises to
    3.77 MB, almost all of it base64 image data.
"""

from __future__ import annotations

import subprocess
import sys

try:
    from mcp.server.mcpserver import MCPServer
except ImportError as exc:  # pragma: no cover - the extra is optional
    raise SystemExit(
        "notekit's MCP server needs the mcp extra: in the clone, run "
        "uv tool install --editable '.[mcp]'"
    ) from exc

#: The CLI, run by the same Python this server runs on, so the server always
#: drives the notekit installed beside it, clone or not.
CLI = [sys.executable, "-m", "notekit.cli"]
TIMEOUT = 180

INSTRUCTIONS = """
notekit reads and edits Apple Notes without silent data loss.

Always run notes_inspect before editing anything. Many notes cannot take a
plain headless edit, and the reason is usually invisible: a note can look like
plain text and still hold note-links or tags, which the body read returns as
bare line breaks.

Classes and what they allow:
  plain      text only. edit, append, rename and copy all work.
  tagged     holds #tags. notes_edit writes the tags back natively,
             through Notes' own model layer, with Notes.app left open, and
             Notes uploads them on its own. Tell the user before applying.
             append, rename and copy refuse it.
  linked     holds note-links to other notes. notes_edit writes them back
             natively, as it does tags. Tell the user before applying.
             append, rename and copy refuse it.
  rich       images, tables or link previews. Use notes_edit with path="paste".
             Tags, note-links and View As sizes are then written natively.
             If the native helper cannot run, a size change is refused;
             allow_size_loss=True writes anyway, only when the user has
             agreed to set the sizes again by hand.
  checklist  refused on the headless and paste paths: checked state cannot
             survive a body write. The native path, when the user asks for
             it, edits, ticks and adds items.
  locked     password protected, refused.

In a working set, a tag is <img data-notekit-tag="#name"> and a note-link is
<img data-notekit-link="UUID" alt="title">: keep one to keep it, delete it to
remove it.

move and trash never rewrite the body, so they work on every note. move takes
off the deletion mark Notes puts on a tag that only the moved note holds.

The paste path drives the user interface: it takes over the screen for a few
seconds and needs Accessibility permission. Tell the user before running it.

The native text path (path="native" on notes_read with format="native",
notes_edit, notes_append, notes_rename and notes_create) edits text and links through Notes'
own model layer, so images, tables, tags and note-links are never rewritten.
Use it ONLY when the user asks for it. notes_read with format="native" writes
note.txt: links are [label](url), attachments are tokens like ⟦image 1⟧ that
must stay once and in order (an image's token may be deleted, which takes the
image out), a new image is ⟦image + /path/to/file.png⟧ on a line of its own,
and a checklist item's line starts with - [ ] or - [x]: change it to tick or
untick the item, add a line with it for a new item, or add or remove it on a
body line. Notes may take a while to upload a native text write; say so rather
than claiming it reached iCloud.

Never use the apple-notes MCP write tools. They are denied, and they destroy
every link in a note on the first read-modify-write cycle.
""".strip()

server = MCPServer(
    name="notekit",
    version="0.0.7",
    instructions=INSTRUCTIONS,
)


def _run(args: list[str]) -> str:
    try:
        proc = subprocess.run(
            [*CLI, *args], capture_output=True, text=True, timeout=TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return (
            f"error: notekit {' '.join(args)} timed out after {TIMEOUT}s. "
            "Notes may be showing a permission prompt."
        )
    out = (proc.stdout or "").rstrip()
    err = (proc.stderr or "").rstrip()
    body = "\n".join(part for part in (out, err) if part)
    if proc.returncode == 0:
        return body or "done"
    # A refusal is a normal, informative outcome here, not a crash. Say so
    # plainly so the model reports the reason instead of retrying.
    label = {2: "REFUSED", 3: "ROLLED BACK"}.get(proc.returncode, "FAILED")
    return f"{label} (exit {proc.returncode})\n{body}"


def _apply_flag(apply: bool) -> list[str]:
    return ["--apply"] if apply else []


@server.tool(
    description=(
        "Folder tree with note counts. Smart folders are marked; they hold no "
        "notes of their own and cannot be a move target."
    )
)
def notes_tree() -> str:
    return _run(["tree"])


@server.tool(
    description=(
        "List notes with their id, class and attachment counts. Optionally "
        "filter by a folder path substring."
    )
)
def notes_list(folder: str | None = None) -> str:
    return _run(["ls"] + (["--folder", folder] if folder else []))


@server.tool(description="Search note titles and snippets.")
def notes_find(query: str) -> str:
    return _run(["find", query])


@server.tool(
    description=(
        "Full fidelity report for one note: its class, which write path it can "
        "take, and its contents including internal note-links, which never "
        "appear in the note body. Run this before any edit."
    )
)
def notes_inspect(note: str) -> str:
    return _run(["inspect", note])


@server.tool(
    description=(
        "Decompose a note into an editable working set at `out`: body.html with "
        "images replaced by placeholders, media/ holding the real bytes, and the "
        "attachment inventory. Edit body.html, then call notes_edit. Returns "
        "paths and a summary, never the note body itself. Do not read files "
        "under media/. format='native', only when the user asks for the native "
        "path, writes note.txt for notes_edit with path='native' instead."
    )
)
def notes_read(note: str, out: str, force: bool = False, format: str = "html") -> str:
    if format not in ("html", "native"):
        return "error: format must be 'html' or 'native'"
    return _run(["read", note, "--out", out, "--format", format]
                + (["--force"] if force else []))


@server.tool(
    description=(
        "Write a working set back to its note. Dry run unless apply=True. "
        "path='headless' is safe and fast but refuses notes holding images, "
        "tables or link previews. path='paste' handles those, but drives the "
        "user interface for a few seconds and needs Accessibility permission, "
        "so warn the user first. A note with tags or note-links, on either "
        "path, has them written back natively through Notes' own model layer "
        "afterwards; tell the user about that too. path='native', only when the "
        "user asks for it, takes a working set from notes_read with "
        "format='native' and edits only the text and links that changed."
    )
)
def notes_edit(
    note: str,
    from_dir: str,
    apply: bool = False,
    path: str = "headless",
    allow_link_loss: bool = False,
    allow_size_loss: bool = False,
) -> str:
    if path not in ("headless", "paste", "native"):
        return "error: path must be 'headless', 'paste' or 'native'"
    return _run(
        ["edit", note, "--from", from_dir, "--path", path]
        + _apply_flag(apply)
        + (["--allow-link-loss"] if allow_link_loss else [])
        + (["--allow-size-loss"] if allow_size_loss else [])
    )


@server.tool(
    description=(
        "Append the contents of an HTML file to the end of a note, restoring "
        "the note's links first so they survive. Dry run unless apply=True. "
        "path='native', only when the user asks for it, adds text and links "
        "(div, p, br and a href only) without rewriting the note, on any note "
        "but a locked or shared one, and with images=[paths] adds image files, "
        "each on a line of its own; from_file may then be empty."
    )
)
def notes_append(
    note: str, from_file: str = "", apply: bool = False, allow_link_loss: bool = False,
    path: str = "headless", images: list[str] | None = None,
) -> str:
    if path not in ("headless", "native"):
        return "error: path must be 'headless' or 'native'"
    if images and path != "native":
        return "error: images need path='native'"
    return _run(
        ["append", note, "--path", path]
        + (["--from", from_file] if from_file else [])
        + [a for img in (images or []) for a in ("--image", img)]
        + _apply_flag(apply)
        + (["--allow-link-loss"] if allow_link_loss else [])
    )


@server.tool(
    description=(
        "Create a note in a folder from an HTML file. The first line becomes "
        "the title. Dry run unless apply=True. path='native', only when the user "
        "asks for it, takes a note.txt instead (text, [label](url) links and "
        "- [ ] checklist items, no attachment tokens) and makes the note "
        "through Notes' own model layer."
    )
)
def notes_create(folder: str, from_file: str, apply: bool = False,
                 path: str = "headless") -> str:
    if path not in ("headless", "native"):
        return "error: path must be 'headless' or 'native'"
    return _run(["create", "--folder", folder, "--from", from_file, "--path", path]
                + _apply_flag(apply))


@server.tool(
    description=(
        "Duplicate a note into a folder, optionally with a new title. Refuses "
        "when the source holds images or note-links, which a copy cannot carry."
    )
)
def notes_copy(
    note: str,
    to: str,
    title: str | None = None,
    apply: bool = False,
    allow_link_loss: bool = False,
) -> str:
    return _run(
        ["copy", note, "--to", to]
        + (["--title", title] if title else [])
        + _apply_flag(apply)
        + (["--allow-link-loss"] if allow_link_loss else [])
    )


@server.tool(
    description=(
        "Change a note's title. This rewrites the first line of the body, so it "
        "carries the same restrictions as editing. Dry run unless apply=True. "
        "path='native', only when the user asks for it, edits just the first "
        "line through Notes' own model layer, on any note but a locked or "
        "shared one."
    )
)
def notes_rename(
    note: str, title: str, apply: bool = False, allow_link_loss: bool = False,
    path: str = "headless",
) -> str:
    if path not in ("headless", "native"):
        return "error: path must be 'headless' or 'native'"
    return _run(
        ["rename", note, "--title", title, "--path", path]
        + _apply_flag(apply)
        + (["--allow-link-loss"] if allow_link_loss else [])
    )


@server.tool(
    description=(
        "Move a note to another folder. Never rewrites the body, so it works on "
        "every note, including ones editing is refused for. Dry run unless "
        "apply=True."
    )
)
def notes_move(note: str, to: str, apply: bool = False) -> str:
    return _run(["move", note, "--to", to] + _apply_flag(apply))


@server.tool(
    description=(
        "Move a note to Recently Deleted, where it stays recoverable for 30 "
        "days. There is no permanent delete. Dry run unless apply=True."
    )
)
def notes_trash(note: str, apply: bool = False) -> str:
    return _run(["trash", note] + _apply_flag(apply))


@server.tool(
    description=(
        "Check that everything the tool needs is in place: Full Disk Access for "
        "the database, Automation access to Notes, and the folder tree."
    )
)
def notes_doctor() -> str:
    return _run(["doctor"])


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
