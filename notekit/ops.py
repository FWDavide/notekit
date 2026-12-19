"""Note operations that are not a body edit.

Split out from `write_headless` because these differ in an important way: some
of them never touch the body, so they are safe on notes that `edit` refuses.

Measured behaviour:

  * `move` is body-safe. A note carrying a live image attachment and two links
    moved folders with links, images, anchors and text all unchanged. It is
    therefore allowed on every note, including ones editing is refused for.
  * `set name` is **not** usable. It returns success and silently does nothing.
    Notes derives a note's title from the first line of its body, so a rename is
    a body edit and inherits every restriction that carries.
  * `delete` moves the note to Recently Deleted with its body intact, verified
    across 25 probe notes. There is no permanent erase on this path.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import osa
from .db import Store

CREATE_NOTE = """
on run argv
    set folderName to item 1 of argv
    set bodyPath to item 2 of argv
    set b to (read (POSIX file bodyPath) as «class utf8»)
    tell application "Notes"
        tell account 1
            set n to make new note at folder folderName with properties {body:b}
            return id of n
        end tell
    end tell
end run
"""

MOVE_NOTE = """
on run argv
    tell application "Notes"
        tell account 1
            move note id (item 1 of argv) to folder (item 2 of argv)
        end tell
    end tell
    return "ok"
end run
"""

TRASH_NOTE = """
on run argv
    tell application "Notes"
        delete note id (item 1 of argv)
    end tell
    return "ok"
end run
"""

ENSURE_FOLDER = """
on run argv
    set folderName to item 1 of argv
    tell application "Notes"
        tell account 1
            if not (exists folder folderName) then
                make new folder with properties {name:folderName}
            end if
            return id of folder folderName
        end tell
    end tell
end run
"""


class FolderNotFound(ValueError):
    pass


class AmbiguousFolder(ValueError):
    pass


@dataclass(frozen=True)
class FolderRef:
    pk: int
    name: str
    path: str


def resolve_folder(store: Store, query: str) -> FolderRef:
    """Find one real folder by name or path. Refuses smart folders.

    A smart folder cannot hold a note: its membership is a saved search. Moving
    a note "into" one would appear to work and change nothing.
    """
    folders = store.folders()
    wanted = query.strip().lower()

    exact = [
        f
        for f in folders.values()
        if f.name.lower() == wanted or store.folder_path(folders, f.pk).lower() == wanted
    ]
    matches = exact or [
        f
        for f in folders.values()
        if wanted in store.folder_path(folders, f.pk).lower()
    ]

    if not matches:
        raise FolderNotFound(f"no folder matches {query!r}")

    real = [f for f in matches if not f.smart]
    if not real:
        raise FolderNotFound(
            f"{query!r} matches only smart folder(s): "
            f"{', '.join(f.name for f in matches)}. A smart folder is a saved "
            f"search and cannot hold a note."
        )
    if len(real) > 1:
        listing = "\n".join(
            f"  {store.folder_path(folders, f.pk)}" for f in real
        )
        raise AmbiguousFolder(f"{len(real)} folders match {query!r}:\n{listing}")

    found = real[0]
    return FolderRef(
        pk=found.pk,
        name=found.name,
        path=store.folder_path(folders, found.pk),
    )


def move(note_id: str, folder_name: str) -> None:
    osa.run(MOVE_NOTE, [note_id, folder_name])


def trash(note_id: str) -> None:
    osa.run(TRASH_NOTE, [note_id])


def create(folder_name: str, body_path: str) -> str:
    """Create a note and return its AppleScript id."""
    return osa.run(CREATE_NOTE, [folder_name, body_path])


def ensure_folder(name: str) -> str:
    return osa.run(ENSURE_FOLDER, [name])
