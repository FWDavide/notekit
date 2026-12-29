<p align="center">
  <img src="assets/notekit.png" alt="notekit" width="180">
</p>

<h1 align="center">notekit</h1>

<p align="center">
  Read and edit Apple Notes on macOS without silently losing links, images or tags.<br>
  <em>It refuses rather than damages.</em>
</p>

<p align="center">
  <a href="https://github.com/FWDavide/notekit/actions/workflows/ci.yml"><img src="https://github.com/FWDavide/notekit/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/FWDavide/notekit/releases/latest"><img src="https://img.shields.io/github/v/release/FWDavide/notekit" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/FWDavide/notekit" alt="License: MIT"></a>
  <a href="#requirements"><img src="https://img.shields.io/badge/macOS-27-black?logo=apple" alt="macOS 27"></a>
</p>

notekit is a command-line tool for reading and editing Apple Notes from a
script or an AI agent. Every write is a dry run until you say `--apply`, is
checked against the Notes database afterwards, and is rolled back if anything
was lost. Where no write can keep what a note holds, notekit refuses and says
why.

> **Status: beta (0.0.10).** It writes to your real notes, and Notes syncs
> them to every device. Try it on a test folder first. Writing tags, note-links
> and image sizes, and editing on the native path, the default, use Apple's private
> frameworks, so those writes run on macOS 27 only (see
> [Requirements](#requirements)) and refuse on any other version. notekit is
> not affiliated with Apple.

## Why it exists

Editing Apple Notes from a script damages them, and the damage is silent.

- **AppleScript's `set body` is lossy, and the loss compounds.** A
  read-modify-write cycle flattens links to underlined text, turns `&amp;` into
  a broken `&amp` that breaks again on the next pass, and splits one line into
  three.
- **Some content is invisible to it.** A note-link, a `#tag` or an image comes
  back from `body of note` as a bare line break. Write that body back and they
  are gone, and the note reads back looking exactly right.
- **The usual check is blind.** Counting links in the body read back through
  AppleScript reports zero for links that are live in the app, so it fails on
  success and passes on loss.

notekit measures before and after every write through the database, a channel
the write does not go through, and every rule in it comes from breaking a note
on purpose.

## Install

With Homebrew (builds both helpers from source; needs Xcode 16 or later):

```bash
brew install FWDavide/notekit/notekit
```

From source, with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/FWDavide/notekit && cd notekit
(cd bridge && swift build -c release)
uv tool install --editable .
```

`--editable` keeps notekit pointing at the clone, which is where it finds the
two helpers it just built. `uv tool update-shell` puts uv's tool folder on your
`PATH` if `notekit` is not found.

Then grant, in System Settings > Privacy & Security, to the terminal app you
run it from:

| Permission | What needs it |
|---|---|
| Full Disk Access | everything: notekit reads the Notes database |
| Automation > Notes | every write |
| Accessibility | only the paste path (`--path paste`), which drives the keyboard |

`notekit doctor` checks each one and says whether both helpers are installed.
`notekit doctor --native` also runs the native helper's preflight: its private
selectors, whether this macOS build is supported, and the replica IDs it keeps.

## A first look

```bash
notekit doctor                       # permissions, the store, the helpers
notekit tree                         # folders, smart folders marked
notekit find "weekly"                # search titles and snippets
notekit inspect "Weekly review"      # what the note holds, and how it may be written
notekit read "Weekly review" --out /tmp/ws
# edit /tmp/ws/note.txt, then:
notekit edit "Weekly review" --from /tmp/ws            # dry run: what would change
notekit edit "Weekly review" --from /tmp/ws --apply    # write, verify, roll back on loss
```

A note can be named by title, by `p1234` (its database key), or by its
AppleScript id. Run `notekit <command> --help` for the options.

| Command | What it does |
|---|---|
| `doctor` | check permissions, the store and the helpers |
| `tree`, `ls`, `find`, `show` | browse folders and notes |
| `inspect` | everything a note holds, its class, and whether Notes has uploaded it |
| `duplicates` | find copies, which share a title and a modified date |
| `read` | decompose a note into an editable working set |
| `edit` | write a working set back |
| `append` | add to the end, without rewriting what is there |
| `create` | make a note from a text file, an HTML file or a working set |
| `copy` | copy a text-only note into a folder |
| `rename` | change the title, which means rewriting the first line |
| `move` | move to another folder, on every note |
| `trash` | move to Recently Deleted; nothing deletes permanently |

## How a write stays safe

1. **Measure.** notekit reads the note from the database through a temporary
   copy, never the live store, and records its text, links, attachments,
   images, tags, note-links and sizes.
2. **Classify.** Each note gets a class, and the class decides which path may
   write it, or that none may.
3. **Snapshot**, then **write**.
4. **Verify** against the database: the text is what was asked for, and nothing
   was lost that the working set did not remove on purpose.
5. **Roll back** on any loss. A rollback never refuses: it restores what it can
   and names the snapshot for the rest.

Writes take **the native path** by default. It changes only what you changed,
through Notes' own model layer, and takes every note but a locked or shared
one. The two older paths, `--path headless` and `--path paste`, rewrite the
whole body, so what they may write depends on the class:

| Class | What the note holds | How `edit` writes it without the native path |
|---|---|---|
| `plain` | text and links | headless, through AppleScript |
| `tagged` | `#tags` | headless, then the tags written natively |
| `linked` | links to other notes | headless, then the note-links written natively |
| `rich` | images, tables, link previews | the paste path (`--path paste`), then tags, note-links and sizes written natively |
| `checklist` | a checklist | refused: native only |
| `locked`, `shared` | | refused on every path |

With `--path headless`, `append` and `rename` take `plain` notes only. `copy` takes `plain` notes only. `move` and `trash` work on
every note, since they never rewrite the body.

**The paste path** converts the body to rich text and pastes it into Notes
through the clipboard and the Accessibility API, the only route that carries
images, tables and link previews. It brings Notes to the front for a few
seconds. Before any keystroke it proves the note on screen is the target, by
comparing the editor's text with the database, and sends nothing if it is not.

**Written natively** means by `notekit-native`, a helper that loads Notes' own
model layer (the private NotesShared framework) and makes each tag, note-link
and View As size the way Notes makes one, in one save, beside a running
Notes.app, which then uploads the change on its own. That can take a few
minutes; `inspect` shows when it has happened. Before anything runs, the helper
checks every private method it uses against a manifest, and it refuses if any
has changed, or on any macOS version but 27. The native path writes everything
this way. On the other two, `edit` does it whenever the note has tags or
note-links, or a paste has image sizes to put back.

`--path headless` and `--path paste` take a working set from `notekit read
--format html`. In it, a tag is `<img data-notekit-tag="#hub">` and a note-link is
`<img data-notekit-link="UUID" alt="title">`. Keep one to keep it, delete it to
remove it, or add one to add it: `notekit show` prints the UUID of the note to
link to. An image keeps its size unless you change its `data-notekit-size`.

### Editing text natively (the default)

The native path edits a note's text and links through Notes' own model layer,
the way typing in Notes would, so nothing the edit does not touch is
rewritten. Images, tables, tags and note-links stay exactly where they are,
which is why it works on `tagged`, `linked` and `rich` notes without the paste
path. It cannot add or remove a tag or note-link, resize an image, or style
new text as a heading or bold: use another path for those.

```bash
notekit read "Weekly review" --out /tmp/ws
# edit /tmp/ws/note.txt, then:
notekit edit "Weekly review" --from /tmp/ws            # dry run
notekit edit "Weekly review" --from /tmp/ws --apply
notekit append "Weekly review" --from addition.html --apply
notekit append "Weekly review" --image photo.png --apply
notekit rename "Weekly review" --title "Weekly review, done" --apply
notekit create --folder "Notes" --from note.txt --apply
```

`note.txt` is the note's text, read from the database. A link is
`[label](url)`, and each attachment is a token such as `⟦image 1 photo.png⟧`,
`⟦tag 2 #hub⟧` or `⟦note-link 3 → Weekend⟧`. Edit the text around the tokens as
you like, and add or remove links, but leave every token where it is, except
an image's: delete an image's token to take the image out, and write
`⟦image + photo.png⟧` on a line of its own to add one (a path in the working set
or an absolute one). Moving an attachment, or taking out one that is not an
image, is refused. Write a literal `[`, `]`, `\`, `⟦`
or `⟧` with a `\` before it. A paragraph you edit keeps its style (a heading
stays a heading), and a new line comes in as body text. A checklist item's
line starts with `- [ ] `, or `- [x] ` when ticked: change it to tick or untick
the item, write a new line with it to add one, or add or remove it on a line
of body text to turn that line into an item or back. Locked and shared notes are
refused, and so is a working set older than the note:
read it again.

`create` makes a new note from a note.txt you write: the first
line is the title, and links and checklist items work as above. It cannot hold
an attachment token; add images afterwards with `append --image`.

Notes uploads a native text edit when it next syncs that note, which can be
well after the edit: in testing, a note Notes had open waited more than an
hour, while a note made natively uploaded at once. The command says whether it
has, and `notekit inspect` shows it later. Opening the note in Notes got it
uploaded within seconds in testing. Nothing is lost while it waits.

## What it will not do

- **Checklists, locked notes and shared notes** are refused: a checked state
  does not survive a body write, and the other two are not safe to touch. The
  native path above is the exception for checklists.
- **Copying a note with images or note-links.** No write can make a faithful
  copy of one; use File > Duplicate Note in Notes, then `notekit move`.
- **A paste while you type.** The paste path takes the keyboard for a few
  seconds. Leave Notes alone while it runs.
- **Anything but the first account** Notes lists, normally iCloud.

## Using it with an AI agent

notekit was built to be driven by an agent through a shell, with a skill that
teaches it the commands and the safety rules:
[skill/apple-notes/SKILL.md](skill/apple-notes/SKILL.md).

For Claude Code, install notekit first, then the skill as a plugin, in Claude
Code:

```
/plugin install notekit --marketplace FWDavide/notekit
```

Before Claude Code 2.1.275, that takes two commands:
`/plugin marketplace add FWDavide/notekit`, then
`/plugin install notekit@notekit`. The skill is then `notekit:apple-notes`.
Allow `Bash(notekit:*)` in your permissions, or approve each command as it
runs. Update it with `claude plugin update notekit@notekit`. For another agent,
use the skill folder as it is.

For a client that cannot run a shell, there is an MCP server. Its tool schemas
cost about 1,700 tokens of context in every session, against about 70 for the
skill's description, which is why the skill comes first. The Homebrew install
leaves the server out, so install from source, then add the extra and register
the server:

```bash
uv tool install --editable '.[mcp]'      # in the clone; replaces the plain install
```

```json
{ "mcpServers": { "notekit": { "command": "notekit-mcp" } } }
```

Mutating tools default to a dry run there too, and no tool returns a note's
body.

## Requirements

- macOS, with Notes set up. Reading and the headless and paste paths are
  tested on macOS 27.
- Native writes (the default path, and tags, note-links and sizes on the
  others) on macOS
  27, any release. They were measured on builds 26A434 and 26B131. On any
  other macOS 27 release, the helper's manifest check guards them: it refuses
  if Apple has changed a private method notekit calls. On another macOS
  version they refuse, so pass `--path headless` or `--path paste` there, which
  still refuse a note with tags or note-links; see [CONTRIBUTING.md](CONTRIBUTING.md#a-new-macos-build) to
  validate one.
- Python 3.11 or later, which uv installs if needed, and Swift 5.9 or later
  to build the helpers.

## Known issues

- A rollback on the paste path can reach Notes' editor and not be saved by
  Notes. The rollback then says so, ROLLBACK INCOMPLETE, and names the
  snapshot to restore from.
- Notes can take more than an hour to upload a native text edit to a note it
  has open (see [Editing text natively](#editing-text-natively-the-default)).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). To report a damaged note or a security
problem, follow [SECURITY.md](SECURITY.md) and do not open a public issue.

## Acknowledgements

notekit was inspired by Federico Viticci's
[RemCTL](https://macstories.net/stories/introducing-remctl-the-power-user-reminders-cli-for-macos-and-ai-agents),
a Reminders command-line tool for AI agents that reaches what Apple's public
API leaves out. notekit shares no code with it and is not affiliated with it.

## License

[MIT](LICENSE), © 2026 Davide Casarin - Future Workshops Limited.
