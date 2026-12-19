# Security

notekit asks for a lot of trust: it reads your whole Notes database and can
change any note in it. This page says exactly what it touches, so you can
decide whether to grant that.

## What it reads

- **The Notes database**, `~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite`,
  opened read-only through SQLite. This is why it needs **Full Disk Access**
  for the terminal you run it from.
- **What Notes.app returns over AppleScript**: a note's body, name and folder.

## What it writes

Notes are only ever changed through Apple's own software, never by writing the
database or its files directly:

- **AppleScript** (`set body`, `make new note`, `move`, `delete`) for headless
  writes. This needs Automation permission for Notes.
- **The paste path** (`notekit-bridge`): rich text put on the clipboard and
  pasted into the note through the Accessibility API. Needs **Accessibility**
  permission, takes over the screen for a few seconds, and hands your clipboard
  back afterwards.
- **The native path** (`notekit-native`): Apple's private NotesShared
  framework, loaded into a separate helper process, writing through the same
  model layer Notes' own extensions use. Used for tags and image sizes by
  default, and for anything else only when you pass `--path native`.

Before every write it takes a snapshot under `~/.notekit/snapshots/`, and after
it checks the result against the database and rolls back on any loss.

Its own files:

| Path | What |
|---|---|
| `~/.notekit/snapshots/` | a copy of each note before it is changed |
| `~/.notekit/logs/bridge.log` | each helper command and its result, with the note text it returns left out. An error can still quote the start of the note that was on screen |
| `~/Library/Application Support/notekit/replicas.json` | notekit's CRDT replica ID for this Mac |
| `/tmp/notekit-*` | scratch files for one write |

## What it never does

- **No network.** notekit makes no network connections of its own. Notes.app
  uploads your changes to iCloud as it would for any edit you make.
- **No telemetry, no analytics, no update checks.**
- **No permanent deletes.** `trash` moves a note to Recently Deleted.

## Private API

The native path uses Apple's private NotesShared and NotesUI frameworks. They
can change in any macOS update. Before every native write the helper checks
every class and method it calls, with its type signature, against a recorded
manifest, and refuses if anything moved. It also refuses on a macOS build it
has not been checked against. A refusal writes nothing.

notekit is not affiliated with, endorsed by, or supported by Apple.

## Reporting a problem

Please report security problems privately, through GitHub's private
vulnerability reporting on this repository (**Security**, then **Report a
vulnerability**), not in a public issue. Include the macOS build
(`sw_vers -buildVersion`) and the output of `notekit doctor`, and **never paste
the contents of your notes**.

A data-loss bug, a write that damaged a note, counts as a security problem
here. Report it the same way.
