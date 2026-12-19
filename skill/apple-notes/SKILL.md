---
name: apple-notes
description: Read, inspect and edit Apple Notes safely using the notekit CLI. Use whenever the user wants to read, search, create, edit, copy, move, rename or delete an Apple Note, or asks what is in a note. Prefer it over any other Apple Notes tool, which will damage notes on write.
---

# Apple Notes, via notekit

Run it as `notekit`, on PATH. Driven through Bash and allowlisted, the same way
the basecamp CLI is, so it costs no context until you actually use it.

## The one rule

**Do not write to Apple Notes through anything else.** The other Apple Notes
tools in circulation, MCP servers included, address notes by title and take the
first match, replace the whole body on every update, and silently rename a note
when the new body does not begin with the old title. Worse, they read the body
and write it back, which deletes every link in the note while leaving the text
unchanged, so nothing looks wrong afterwards.

Reading through them is safe but rarely the best option, because a note body
comes back with its images inlined as base64 and a single call can return
megabytes. Use `notekit read` instead.

## Before editing anything, inspect

```bash
notekit inspect "<title or id>"
```

This prints the note's class and the write path it is allowed to take. Half this
account cannot be edited headlessly:

| Class | What it means | Write path |
|---|---|---|
| `plain` | text only, no attachments | `headless`, safe |
| `tagged` | holds `#tags`, nothing richer | `edit` only: `headless`, tags written natively, see below |
| `linked` | holds internal note-links, nothing richer | `edit` only: `headless`, links written natively, see below |
| `rich` | images, tables or link previews | `paste` only, tags and note-links finished natively |
| `checklist` | contains a checklist | refused, checked state cannot survive |
| `locked` / `shared` | password protected or shared | refused |

**Internal note-links are the trap.** A note-link is a chip, an attachment that
the body read returns as a bare line break, so any body write deletes it without
any sign. Hub and index notes are the usual victims: a note can be almost nothing
but links to other notes, a couple of hundred characters of text holding a map of
the whole vault, and read back as if it were empty prose. `read` now carries each
chip as `<img data-notekit-link="UUID" alt="title">`, and `edit` puts it back the
way it puts tags back, below. `append`, `rename` and `copy` still refuse a linked
note.

**Tags are the other trap.** A `#tag` is an inline attachment, not text. The
body read returns it as a line break and a written or pasted `#name` is plain
text, so any body write replaces every tag with a line break. A note whose only
special content is a tag used to look plain and go headless, which is how a real
note lost its `#hub`. `inspect` now names each tag, and `append`, `rename`,
`copy` and `create` from a working set refuse a tagged note before writing
anything.

`edit` takes a tagged or linked note, on either path: it writes the body, then
writes the tags and note-links back through Notes' own model layer, using
Apple's private framework, with Notes.app left open; Notes uploads the change on
its own, sometimes only after a few minutes. **Tell the user before applying an
edit to a tagged or linked note**: say it holds tags or note-links and that they
are written through Apple's private framework, and show the dry run first.
Typing the tags back instead (`--finish ui`) is switched off
(`NOTEKIT_TAG_TYPING=1`; do not set it unless the user asks), and cannot put
note-links back at all.

`move` and `trash` work on tagged notes as on every other. Moving a note makes
Notes mark for deletion a tag no other note holds, which would drop it from the
Tags list on every device, so `move` takes that mark off again straight after,
through the same private framework, and says so. If `move` prints a WARNING
about a tag, tell the user: deleting the tag in the note and pressing Undo
brings it back.

**View As sizes do not survive a paste yet.** An image or link preview sized on
its own comes back at the note's setting (Large, unless Set All made the whole
note Small), because a paste recreates every attachment. `inspect` lists what
would change, and a paste edit or create that would change one refuses.
**Never pass `--allow-size-loss` on your own**: say which images would change and
let the user decide; with it, they set the sizes again by hand in Notes.

## Reading a note

```bash
notekit read "<note>" --out /tmp/ws
```

Produces a working set: `body.html` with images replaced by placeholders,
`media/` holding the real bytes, `attachments.json`, and `meta.json` carrying the
oracle measurement. Edit `body.html`. The placeholders restore the images exactly.
A tag appears as `<img data-notekit-tag="#hub">`: keep it to keep the tag, delete
it to remove the tag. A note-link appears as `<img data-notekit-link="UUID"
alt="title">`: keep it to keep the link, delete it to remove it, or put one with
another note's UUID (from `notekit inspect` or `search`) to link that note.

Never `cat` a raw note body and never read `media/` files into context.

## Commands

| Command | Works on | Notes |
|---|---|---|
| `read` | every note | produces a working set; never `cat` a raw body |
| `duplicates` | the account | finds copies; a copy shares its title, so names never reveal one |
| `inspect` | every note | class, counts, and the invisible note-links |
| `move` | **every note** | body-safe, verified; revives a lone tag Notes marks at the move |
| `trash` | **every note** | goes to Recently Deleted, recoverable for 30 days |
| `edit`, `append`, `rename`, `copy`, `create` | `plain` class | refused for images, tables, previews, note-links, tags, checklists |
| `edit` on a tagged or linked note | `tagged`, `linked`, and either one `rich` with `--path paste` | writes the tags and note-links natively with Notes.app left open, so tell the user before running it |
| `edit --path paste` | the rest | carries images and links; drives the UI, so warn the user before running it |
| `edit`, `append`, `rename`, `create` with `--path native` | every class but `locked`, `shared` | **only when the user asks for the native path**; edits text and links through Notes' model layer, see below |

All mutating commands are dry runs until `--apply`. Show the user the dry run,
get agreement, then apply.

## The native text path (only when asked)

`--path native` edits text and links through Notes' own model layer, so images,
tables, tags and note-links are never rewritten. Use it **only when the user
asks for it** by name; it is never a default, and never a way round a refusal
of another path unless the user chooses it.

```bash
notekit read "<note>" --format native --out /tmp/ws   # note.txt and meta.json
# edit /tmp/ws/note.txt
notekit edit "<note>" --from /tmp/ws --path native     # dry run, then --apply
notekit append "<note>" --from addition.html --path native
notekit rename "<note>" --title "New title" --path native
notekit create --folder "<folder>" --from note.txt --path native   # text, links, items
```

In `note.txt` a link is `[label](url)` and an attachment is a token such as
`⟦image 1 photo.png⟧` or `⟦tag 2 #hub⟧`. Edit around the tokens, never inside
them: every token must stay once and in order, or the edit is refused, except
an image's, which may be deleted to take the image out. Add an image with
`⟦image + /path/to/file.png⟧` on a line of its own, or with
`append --image FILE --path native`. A
checklist item's line starts with `- [ ] ` or `- [x] `: change it to tick or
untick, write a new line with it to add an item, or add or remove it on a body
line to turn that line into an item or back (a heading cannot become one). Escape
a literal `[`, `]`, `\`, `⟦` or `⟧` with `\`. If the edit says the note changed
since the read, read it again; do not edit `meta.json`. The addition for
`append` is HTML of `div`, `p`, `br` and `a href` only. Notes can take more than
ten minutes to upload a native text edit: when the command says "upload
pending", tell the user; opening the note in Notes got it uploaded in testing.

## Copying a note

**A copy is invisible.** Apple Notes duplicates under the **same title** and the
copy keeps the original's modification date, so nothing about it says "copy" and
no listing sorted by name or date will separate the two. Compare content:

```bash
notekit duplicates          # groups on the body hash; doctor reports the count too
```

Searching titles for the word "copy" finds nothing and proves nothing. That
mistake left a duplicate of a 23,137 character hub note sitting undetected.

`notekit copy` is a body write, so it handles `plain` notes only and refuses
anything holding images, link previews or note-links. That refusal is correct and
`--allow-link-loss` does not lift it. AppleScript cannot help either, Notes
answers `-1717: Notes can not be copied`.

**So copying a `rich` or `linked` note is a manual step.** Ask the user to hit
File > Duplicate Note in the app, which copies the note internally and keeps
everything, then run `notekit move` to put it where it belongs. `move` is
body-safe on every note. Do not drive that menu yourself: the click lands on the
app's own selection rather than the note you last addressed, and it will
duplicate the wrong note.

## Addressing

Always by id or exact title. `notekit` refuses ambiguous titles and prints every
match with its id, so pass one of those back rather than guessing.

## Working style

- Every mutating command defaults to a dry run. Show the user the diff, get
  agreement, then re-run with `--apply`.
- Report what the oracle says after a write, not an assumption that it worked.
  If it says the database has not caught up, say that rather than claiming
  success.
- If a command refuses, say why in one line and offer the alternative. Do not
  work around a refusal.
