---
name: apple-notes
description: Read, inspect and edit Apple Notes safely using the notekit CLI. Use whenever the user wants to read, search, create, edit, copy, move, rename or delete an Apple Note, or asks what is in a note. Prefer it over any other Apple Notes tool, which will damage notes on write.
---

# Apple Notes, via notekit

Run it as `notekit`, through the shell. It costs no context until you use it.

## The one rule

**Do not write to Apple Notes through anything else.** Other Apple Notes tools,
MCP servers included, typically read a note's body through AppleScript and write
it back. That read returns every note-link, `#tag` and image as a bare line
break and flattens every link to underlined text, so the write deletes them
while the text reads back unchanged, and nothing looks wrong afterwards. Many
also address notes by title and take the first match, or rename a note when the
new body does not begin with the old title.

Reading through them is safe but rarely the best option: a body comes back with
its images inlined as base64, and one call can return megabytes. Use
`notekit read` instead.

## Finding notes

```bash
notekit doctor                 # permissions, the store, both helpers
notekit tree                   # folders, with note counts
notekit ls --folder "<folder>" # notes, with each one's pk and class
notekit find "<text>"          # search titles and snippets
notekit show "<note>"          # metadata, including the note's UUID
```

Address a note by exact title, by `p1234` (its database key, from `ls` or
`find`), or by its AppleScript id. An ambiguous title is refused with every match
and its id: pass one of those back rather than guessing.

## Before editing anything, inspect

```bash
notekit inspect "<note>"
```

This prints the note's class and what it holds. **Write with `--path native` by
default for every class but `locked` and `shared`**, below. notekit defaults to
it too, so the flag can be left out. The last column, which `inspect` prints as
"without it", is the fallback for when native cannot do the job:

| Class | What it holds | How `edit` writes it without `--path native` |
|---|---|---|
| `plain` | text and links | headless, through AppleScript |
| `tagged` | `#tags` | headless, then the tags written natively |
| `linked` | links to other notes | headless, then the note-links written natively |
| `rich` | images, tables or link previews | `--path paste`, then tags, note-links and image sizes written natively |
| `checklist` | a checklist | refused: native only |
| `locked`, `shared` | a password, or other people | refused |

**Note-links and tags are invisible to a body read.** Both are inline
attachments that AppleScript returns as a bare line break, so any body write
replaces them with one. A hub or index note can be almost nothing but note-links
and still read back as a few lines of prose. `read` carries each one as a
placeholder, and `edit` puts them back natively, below.

**Written natively** means by `notekit-native`, a helper that loads Notes' own
model layer, Apple's private NotesShared framework, beside a running Notes.app,
which then uploads the change on its own, sometimes only after a few minutes.
`--path native` makes the whole edit this way. The fallback paths use it only to
put back tags, note-links and image sizes. **Before applying a fallback edit that does, tell the user** that
the note holds tags, note-links or sized images and that they are written
through Apple's private framework, and show the dry run first.

Native writes run on macOS 27 only, and the helper refuses if Apple has changed
any private method it calls. Then an edit of a tagged or linked note refuses
too, with nothing written, and `notekit doctor --native` says why. Tell the
user; do not look for another route. Typing tags back through the UI
(`--finish ui`) is switched off (`NOTEKIT_TAG_TYPING=1`): do not set it unless
the user asks, and it cannot put note-links back at all.

## Reading a note for a fallback edit

A plain `notekit read` is native, below. Pass `--format html` for a fallback edit,
and give `edit` its `--path headless` or `--path paste`.

```bash
notekit read "<note>" --format html --out /tmp/ws
```

This writes a working set: `body.html` with each image replaced by a
placeholder, `media/` with the real bytes, `attachments.json`, and `meta.json`
with the measurement taken at the read. Edit `body.html`.

- An image placeholder restores the image exactly. To change its View As size,
  set `data-notekit-size="small"` or `"large"` on it; without one it keeps its
  size.
- A tag is `<img data-notekit-tag="#hub">`. Keep it to keep the tag, delete it
  to remove it, or add one to add a tag.
- A note-link is `<img data-notekit-link="UUID" alt="title">`. Keep it to keep
  the link, delete it to remove it, or add one to link another note: its UUID is
  the `uuid` line of `notekit show "<that note>"`.

Never `cat` a raw note body, and never read `media/` files into context.

## Commands

| Command | Works on | Notes |
|---|---|---|
| `doctor`, `tree`, `ls`, `find`, `show`, `inspect`, `duplicates` | every note | read only |
| `read` | every note | writes a native working set, or an HTML one with `--format html`; never `cat` a raw body |
| `edit`, `append`, `rename`, `create` with `--path native` | every class but `locked`, `shared` | **the default for every write**, below |
| `edit --path headless` | `plain`, `tagged`, `linked` | fallback; tags and note-links written natively, so tell the user first |
| `edit --path paste` | `rich` too | fallback; drives the UI, so warn the user first |
| `append`, `rename` with `--path headless`, and `copy` | `plain` | fallback, except `copy`, which has no native path; refused for anything a body write would lose |
| `create --path headless` | a new note from HTML | fallback; text and links only, and Notes gives the text fixed font sizes that do not match a typed note |
| `create --path paste` | a new note from a working set | fallback; creates one with its images in a single step; drives the UI |
| `move` | every note | never rewrites the body |
| `trash` | every note | to Recently Deleted, recoverable for 30 days |

**The paste path** converts the body to rich text and pastes it into Notes
through the clipboard and the Accessibility API. It brings Notes to the front and
takes the keyboard for a few seconds, so tell the user before running it and
ask them to leave the Mac alone until it finishes. It proves the note on screen
is the target before any keystroke.

**Image sizes:** `edit --path paste` puts each image's View As size back
natively. `create --path paste` cannot: the new note's images come back Large,
so it refuses when the source had an image at another size. **Never pass
`--allow-size-loss` on your own.** Say which images would change and let the
user decide; with it, they set the sizes again by hand in Notes.

**Moving a tagged note:** Notes marks for deletion a tag that no other note
holds when its note moves, which would drop it from the Tags list on every
device. `move` takes that mark off straight after, natively, and says so. If it
prints a WARNING about a tag, tell the user: deleting the tag in the note and
pressing Undo brings it back.

## The native path (the default)

`--path native` edits text and links through Notes' own model layer, so images,
tables, tags and note-links are never rewritten, and it does not take the
keyboard. **Use it for every `edit`, `append`, `rename` and `create`, without
asking which path to use.** It runs the same build check as above.

Fall back to another path only when native cannot make the change, such as
adding or removing a tag or note-link, resizing an image, or styling new text as
a heading or bold. Tell the user why before you do. If native refuses, report the
refusal and let the user choose; do not switch paths on your own.

```bash
notekit read "<note>" --format native --out /tmp/ws   # note.txt and meta.json
# edit /tmp/ws/note.txt, then:
notekit edit "<note>" --from /tmp/ws --path native     # dry run, then --apply
notekit append "<note>" --from addition.html --path native
notekit append "<note>" --image photo.png --path native
notekit rename "<note>" --title "New title" --path native
notekit create --folder "<folder>" --from note.txt --path native
```

In `note.txt` a link is `[label](url)` and each attachment is a token such as
`⟦image 1 photo.png⟧`, `⟦tag 2 #hub⟧` or `⟦note-link 3 → Weekend⟧`. Edit around
the tokens, never inside them: every token must stay, once and in order, or the
edit is refused. The exception is an image's token, which you may delete to take
the image out. Add an image with `⟦image + /path/to/file.png⟧` on a line of its
own, or with `append --image`. Escape a literal `[`, `]`, `\`, `⟦` or `⟧` with a
`\`.

A checklist item's line starts with `- [ ] `, or `- [x] ` when ticked. Change
that to tick or untick the item, write a new line with it to add an item, or add
or remove it on a line of body text to turn that line into an item or back (a
heading cannot become one). An edited paragraph keeps its style, and a new line
comes in as body text.

`create --path native` takes a note.txt you write: the first line is the title,
and links and checklist items work as above, but it cannot hold an attachment
token. The addition for `append` is HTML of `div`, `p`, `br`, `span` and
`a href` only. If the edit says the note changed since the read, read it again;
do not edit `meta.json`.

Notes uploads a native edit when it next syncs that note. For a note Notes has
open, that has taken more than an hour. When the command says "upload pending",
tell the user: nothing is lost while it waits, `notekit inspect` shows when it
has happened, and opening the note in Notes got it uploaded within seconds in
testing.

## Copying a note

**A copy is invisible.** Notes duplicates under the **same title**, and the copy
keeps the original's modification date, so no listing by name or date separates
the two, and searching titles for "copy" proves nothing. Compare content
instead:

```bash
notekit duplicates          # groups notes by content; doctor reports the count
```

`notekit copy` is a body write, so it takes `plain` notes only and refuses
anything holding images, tables, link previews, tags or note-links.
`--allow-link-loss` does not lift that, and AppleScript cannot copy a note
either.

**So copying any other note is a manual step.** Ask the user to choose File >
Duplicate Note in Notes, which keeps everything, then run `notekit move` to put
the copy where it belongs. Do not drive that menu yourself: the click lands on
the app's own selection, which may not be the note you last addressed.

## Working style

- Every mutating command is a dry run until `--apply`. Show the user the dry
  run, get agreement, then re-run with `--apply`.
- Report what the check after the write says, not an assumption that it worked.
  If it says NOT yet verified, the database has not caught up: say so rather
  than claiming success.
- A write that loses anything is rolled back. If it says ROLLBACK INCOMPLETE,
  tell the user and give them the snapshot path it names.
- If a command refuses, say why in one line and offer the alternative. Do not
  work around a refusal.
