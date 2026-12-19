"""AppleScript execution, done the way that survives real note content.

Three rules here were paid for in this codebase and are not negotiable:

  * Run `osascript <file> <args>` with `on run argv`, never `osascript -e`.
    Arguments passed through `-e` are interpreted according to process locale,
    which corrupts emoji and accented text, and force the caller into hand-rolled
    quote escaping. Most Apple Notes tooling does exactly that.
  * Have AppleScript write note bodies straight to a file. The largest note in
    a real account reaches several megabytes. Nothing that size should cross stdout,
    let alone a model's context.
  * A zero-byte read is ambiguous. It is either a genuinely empty note or a silent
    read failure, and treating the second as the first is what blanked eight vault
    notes. Confirm `body` and `plaintext` are both empty before believing it.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

DEFAULT_TIMEOUT = 180


class AppleScriptError(RuntimeError):
    pass


def run(source: str, args: list[str], timeout: int = DEFAULT_TIMEOUT) -> str:
    """Run an AppleScript from a temp file with real arguments."""
    with tempfile.NamedTemporaryFile(
        "w", suffix=".applescript", delete=False, encoding="utf-8"
    ) as fh:
        fh.write(source)
        path = fh.name
    try:
        proc = subprocess.run(
            ["osascript", path, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise AppleScriptError(
            f"osascript timed out after {timeout}s. Notes may be showing a "
            f"permission prompt, or iCloud sync is stalled."
        ) from exc
    finally:
        os.unlink(path)
    if proc.returncode != 0:
        raise AppleScriptError(proc.stderr.strip() or "osascript failed")
    return proc.stdout.rstrip("\n")


DUMP_BODY = """
on run argv
    set noteId to item 1 of argv
    set outPath to item 2 of argv
    tell application "Notes"
        set b to body of note id noteId
    end tell
    set fh to open for access (POSIX file outPath) with write permission
    set eof fh to 0
    write b to fh as «class utf8»
    close access fh
    return "ok"
end run
"""

CHECK_EMPTY = """
on run argv
    tell application "Notes"
        set n to note id (item 1 of argv)
        set b to body of n
        set p to plaintext of n
    end tell
    if (length of b) is 0 and (length of p) is 0 then
        return "empty"
    end if
    return "not-empty"
end run
"""

# Every property is assigned to a variable before it is used. Chaining, as in
# `length of plaintext of n`, fails with a -1700 coercion error on real notes,
# the same way `id of container of n` does. Two-step assignment works everywhere.
NOTE_FACTS = """
on run argv
    tell application "Notes"
        set n to note id (item 1 of argv)
        set c to container of n
        set nm to name of n
        set fid to id of c
        set fnm to name of c
        set p to plaintext of n
        set plen to length of p
        set acount to count of attachments of n
        set lockd to password protected of n
        set shrd to shared of n
        set out to nm & tab & fid & tab & fnm & tab & (plen as text) & tab & ¬
            (acount as text) & tab & (lockd as text) & tab & (shrd as text)
    end tell
    return out
end run
"""


def dump_body(note_id: str, out_path: Path, timeout: int = DEFAULT_TIMEOUT) -> Path:
    """Write a note's body HTML to disk without it passing through Python."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    run(DUMP_BODY, [note_id, str(out_path)], timeout=timeout)
    return out_path


def is_genuinely_empty(note_id: str) -> bool:
    """True only when body and plaintext are both zero length."""
    return run(CHECK_EMPTY, [note_id]) == "empty"


def note_facts(note_id: str) -> dict:
    """The few facts only the app knows: locked and shared flags."""
    parts = run(NOTE_FACTS, [note_id]).split("\t")
    if len(parts) != 7:
        raise AppleScriptError(f"Unexpected NOTE_FACTS output: {parts!r}")
    name, folder_id, folder_name, plain_len, atts, locked, shared = parts
    return {
        "name": name,
        "folder_id": folder_id,
        "folder_name": folder_name,
        "plaintext_length": int(plain_len),
        "attachments": int(atts),
        "locked": locked == "true",
        "shared": shared == "true",
    }
