"""notekit command line: every command, its dry run and its report.

Reads go through a copy of the database. Every write is a dry run until
`--apply`, and the writing itself is in the write_* and native_* modules.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from . import (
    chips,
    ids,
    ops,
    oracle,
    osa,
    protobuf,
    reconstruct,
    sizes,
    snapshot,
    tags,
    write_native,
)
from . import decompose as dcmp
from . import duplicates as dup
from . import write_headless as whl
from . import write_paste as wpaste
from . import write_tags as wtags
from .classify import REASONS as RISK_REASONS
from .classify import Path as WritePath
from .classify import Risk, classify
from .db import STORE, NotesStoreUnavailable, Store


def _ts(value: float | None) -> str:
    if value is None:
        return "-"
    return dt.datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")


def _die(msg: str, code: int = 1) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return code


# ---- commands ---------------------------------------------------------


def _version() -> str:
    from importlib import metadata

    try:
        return metadata.version("notekit")
    except metadata.PackageNotFoundError:
        return "unknown"


def cmd_doctor(args) -> int:
    ok = True
    print("notekit doctor")
    print()

    print(f"  Notes database   {STORE}")
    try:
        with Store() as store:
            folders = store.folders()
            notes = store.live_notes()
        print(f"  Full Disk Access ok, {len(folders)} folders, {len(notes)} live notes")
    except NotesStoreUnavailable as exc:
        print(f"  Full Disk Access FAILED, {exc}")
        return 1

    try:
        osa.run('on run argv\n  return "ok"\nend run', [])
        print("  osascript        ok")
    except Exception as exc:  # noqa: BLE001
        print(f"  osascript        FAILED, {exc}")
        ok = False

    try:
        with Store() as store:
            ref = ids.NoteRef(notes[0].pk, ids.store_uuid(store))
        osa.note_facts(ref.applescript_id)
        print("  Notes automation ok")
    except Exception as exc:  # noqa: BLE001
        print(f"  Notes automation FAILED, {exc}")
        print("                   Grant Automation access in System Settings.")
        ok = False

    smart = [f.name for f in folders.values() if f.smart]
    print(f"  smart folders    {len(smart)}: {', '.join(smart)}")

    # A copy carries the original's title and modified date, so it is invisible
    # unless something compares content. Report it here rather than waiting to
    # be asked, because the account looks clean either way.
    try:
        with Store() as store:
            report = dup.find(_candidates(store))
        if report:
            print(
                f"  duplicates       {report.total_extra_notes} copy(ies) in "
                f"{len(report.identical)} group(s), "
                f"{len(report.title_collisions)} title collision(s)"
            )
            print("                   Run `notekit duplicates` for the detail.")
        else:
            print("  duplicates       none")
    except Exception as exc:  # noqa: BLE001
        print(f"  duplicates       check FAILED, {exc}")
        ok = False

    # The helpers are optional: without them, the paste path, and edits of
    # tagged, linked or sized notes, refuse. So a missing one is reported, not
    # failed.
    if wpaste.bridge_available():
        print(f"  paste bridge     ok, {wpaste.BRIDGE}")
    else:
        print("  paste bridge     not installed: edit --path paste and create")
        print("                   --path paste refuse")
    if write_native.available():
        problems = write_native.preflight()
        if problems:
            print(f"  native helper    {write_native.HELPER}, but it cannot run here:")
            for problem in problems:
                print(f"                   - {problem}")
        else:
            print(f"  native helper    ok, {write_native.HELPER}, macOS build "
                  f"{_build_phrase(write_native.macos_build())}")
    else:
        print("  native helper    not installed: edits of tagged, linked or sized")
        print("                   notes refuse")
    if getattr(args, "native", False):
        ok = _doctor_native() and ok
    print()
    print("  ok" if ok else "  some checks failed")
    return 0 if ok else 1


def _doctor_native() -> bool:
    """The native path in detail: the helper's manifest,
    protocol and NotesShared, Notes.app, and this Mac's replica IDs."""
    from . import replica as replica_mod

    print()
    print("  native path (the default for writes)")
    if not write_native.available():
        print("    helper         not installed; build it with `cd bridge && swift build -c release`")
        return False
    try:
        report = write_native.run("preflight")
    except write_native.NativeError as exc:
        print(f"    helper         FAILED to run: {exc}")
        return False
    good = bool(report.get("ok"))
    print(f"    protocol       {report.get('protocol')} (notekit expects "
          f"{write_native.PROTOCOL})")
    print(f"    NotesShared    {report.get('notes_shared', '?')}")
    print(f"    manifest       {report.get('entries', '?')} private selectors, "
          + ("all as expected" if good else "CHANGED"))
    for problem in report.get("problems") or ([report["error"]] if report.get("error") else []):
        print(f"                   - {problem}")
    build = write_native.macos_build()
    supported = write_native.build_status(build) != "unsupported"
    print(f"    macOS build    {_build_phrase(build)}")
    running = write_native.notes_running()
    print(f"    Notes.app      {'running' if running else 'not running'}; a native write "
          "leaves it as it is, and Notes uploads the note on its own")
    try:
        bindings = replica_mod.Replicas(replica_mod.ROOT)._load()
        hardware = replica_mod.hardware_uuid()
    except Exception as exc:  # noqa: BLE001
        print(f"    replica IDs    could not be read: {exc}")
        return False
    mine = [b for b in bindings if b.hardware == hardware]
    if mine:
        notes = sum(len(b.marks) for b in mine)
        retired = sum(len(b.retired) for b in mine)
        print(f"    replica IDs    {len(mine)} account(s) on this Mac, {notes} note(s) "
              f"written natively, {retired} retired")
    else:
        print("    replica IDs    none yet; the first native write makes one per account")
    print(f"                   kept in {replica_mod.ROOT}")
    return good and supported


def _build_phrase(build: str) -> str:
    """How doctor names this Mac's build for native writes."""
    status = write_native.build_status(build)
    if status == "validated":
        return f"{build}, validated"
    if status == "supported":
        return (f"{build}, supported ({write_native.supported_versions()}); "
                f"validated: {', '.join(sorted(write_native.VALIDATED_BUILDS))}")
    return (f"{build}, NOT supported: native writes run on "
            f"{write_native.supported_versions()}")


def cmd_tree(args) -> int:
    with Store() as store:
        folders = store.folders()
        notes = store.live_notes()
        counts: dict[int | None, int] = {}
        for n in notes:
            counts[n.folder_pk] = counts.get(n.folder_pk, 0) + 1

        children: dict[int | None, list] = {}
        for f in folders.values():
            children.setdefault(f.parent_pk, []).append(f)

        def walk(parent, depth):
            for f in sorted(children.get(parent, []), key=lambda x: x.name):
                tag = "  [smart]" if f.smart else ""
                count = "" if f.smart else f"  {counts.get(f.pk, 0)}"
                print(f"{'  ' * depth}{f.name}{count}{tag}")
                walk(f.pk, depth + 1)

        walk(None, 1)
        print()
        print(f"  {len(notes)} live notes")
        print(
            "  smart folders hold no notes of their own; their members are "
            "counted in the real folder they live in"
        )
    return 0


def cmd_ls(args) -> int:
    with Store() as store:
        folders = store.folders()
        uuid = ids.store_uuid(store)
        notes = store.live_notes()
        if args.folder:
            want = args.folder.lower()
            notes = [
                n
                for n in notes
                if want in store.folder_path(folders, n.folder_pk).lower()
            ]
        notes.sort(key=lambda n: n.modified or 0, reverse=True)

        if args.json:
            print(
                json.dumps(
                    [
                        {
                            "id": ids.applescript_id(uuid, n.pk),
                            "pk": n.pk,
                            "title": n.title,
                            "folder": store.folder_path(folders, n.folder_pk),
                            "modified": _ts(n.modified),
                            "attachments": len(n.attachments),
                            "class": classify(n).primary.value,
                        }
                        for n in notes
                    ],
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0

        print(f"{'pk':>6}  {'class':9} {'att':>4}  {'modified':16}  title")
        for n in notes:
            c = classify(n)
            print(
                f"p{n.pk:<5}  {c.primary.value:9} {len(n.attachments):>4}  "
                f"{_ts(n.modified):16}  {n.title or '<untitled>'}"
            )
        print(f"\n  {len(notes)} notes")
    return 0


def cmd_find(args) -> int:
    with Store() as store:
        folders = store.folders()
        query = args.query.lower()
        hits = [
            n
            for n in store.live_notes()
            if query in (n.title or "").lower()
            or query in (n.snippet or "").lower()
        ]
        for n in sorted(hits, key=lambda n: n.modified or 0, reverse=True):
            print(
                f"p{n.pk:<5}  {classify(n).primary.value:9}  "
                f"{store.folder_path(folders, n.folder_pk)}  {n.title!r}"
            )
        print(f"\n  {len(hits)} matches")
    return 0


def _candidates(store) -> list[dup.Candidate]:
    folders = store.folders()
    out = []
    for n in store.live_notes():
        o = oracle.measure(store, n)
        out.append(
            dup.Candidate(
                pk=n.pk,
                title=n.title,
                folder=store.folder_path(folders, n.folder_pk),
                text_sha256=o.text_sha256,
                text_length=o.text_length,
                attachments=o.attachments,
                images=o.images,
                note_links=o.note_links,
                modified=n.modified,
            )
        )
    return out


def _print_member(c: dup.Candidate, tag: str = "") -> None:
    profile = f"{c.attachments} att, {c.images} img, {c.note_links} note-links"
    suffix = f"  {tag}" if tag else ""
    print(f"      p{c.pk:<6} {c.folder}  {c.title!r}  {profile}{suffix}")


def cmd_duplicates(args) -> int:
    with Store() as store:
        report = dup.find(_candidates(store))

    if args.json:
        print(
            json.dumps(
                {
                    "identical": [
                        {"sha": g.key, "notes": [c.pk for c in g.notes]}
                        for g in report.identical
                    ],
                    "title_collisions": [
                        {"title": g.key, "notes": [c.pk for c in g.notes]}
                        for g in report.title_collisions
                    ],
                    "empty": [c.pk for c in report.empty],
                },
                indent=2,
            )
        )
        return 1 if report else 0

    print("notekit duplicates")
    print()

    if report.identical:
        print("  identical content, so one note is a copy of another")
        for g in report.identical:
            first = g.oldest
            print(f"    {first.text_length:,} chars  sha {g.key[:8]}")
            _print_member(first, "oldest")
            for c in g.extras:
                _print_member(c)
            if not g.identical_attachments:
                print(
                    "      attachment profiles differ. A UI duplicate drops "
                    "rows with no anchor left"
                )
                print(
                    "      in the text, which are leftovers rather than content."
                )
        print()

    if report.title_collisions:
        print("  one title on notes whose content differs, so a title will not resolve")
        for g in report.title_collisions:
            print(f"    {g.key!r}")
            for c in g.notes:
                _print_member(c)
        print()

    if not report:
        print("  no duplicates")
        if report.empty:
            print(
                f"  {len(report.empty)} note(s) are empty and are not counted "
                "as copies of each other"
            )
        return 0

    print(
        f"  {len(report.identical)} identical group(s), "
        f"{report.total_extra_notes} note(s) beyond the first of their group, "
        f"{len(report.title_collisions)} title collision(s)"
    )
    if report.empty:
        print(
            f"  {len(report.empty)} empty note(s) excluded; they all share the "
            "hash of the empty string"
        )
    print()
    print("  Apple Notes duplicates a note under the SAME title and keeps the")
    print("  original's modified date, so a copy is invisible to any search by")
    print("  name or by date. Compare content, never names.")
    print()
    print("  Nothing here is deleted. Check a pair with `notekit inspect pNNNN`")
    print("  and remove one with `notekit trash pNNNN` once you are sure.")
    return 1


def cmd_show(args) -> int:
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        folders = store.folders()
        # The note's own UUID, uppercase as a working set writes it: put it in
        # <img data-notekit-link="UUID"> in another note to link to this one.
        uuid = store.note_identifier(ref.pk)
        print(f"  id        {ref.applescript_id}")
        print(f"  uuid      {uuid.upper() if uuid else '-'}")
        print(f"  title     {note.title!r}")
        print(f"  folder    {store.folder_path(folders, note.folder_pk)}")
        print(f"  created   {_ts(note.created)}")
        print(f"  modified  {_ts(note.modified)}")
        print(f"  class     {classify(note).primary.value}")
    return 0


def cmd_inspect(args) -> int:
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        folders = store.folders()

        locked = shared = False
        try:
            facts = osa.note_facts(ref.applescript_id)
            locked, shared = facts["locked"], facts["shared"]
        except Exception:  # noqa: BLE001
            pass

        cls = classify(note, locked=locked, shared=shared)
        measured = oracle.measure(store, note)

        print(f"  {note.title!r}")
        print(f"  {ref.applescript_id}")
        print(f"  folder {store.folder_path(folders, note.folder_pk)}")
        print()
        print(f"  class       {cls.primary.value}")
        tagged = (
            ", then its tags are written natively (edit only; Notes.app stays "
            "open)"
            if measured.hashtags and cls.path is not WritePath.REFUSE
            else ""
        )
        if cls.primary in (Risk.LOCKED, Risk.SHARED):
            print(f"  write path  {cls.path.value}")
        else:
            print("  write path  native, the default: nothing an edit does not touch "
                  "is rewritten")
            print(f"  without it  {cls.path.value}{tagged}")
        for line in cls.explain():
            print(f"    - {line}")
        print()
        print("  contents")
        print(f"    text            {measured.text_length:,} characters")
        print(f"    attachments     {measured.attachments} rows, "
              f"{measured.referenced_attachments} anchored in the text")
        print(f"      images        {measured.images}")
        print(f"      link previews {measured.url_previews}")
        print(f"      tables        {measured.tables}")
        print(f"      note-links    {measured.note_links}")
        print(f"      tags          {len(measured.hashtags)}")
        sized = sizes.located_in(store, note)
        if sized or note.attachment_view != sizes.DEFAULT:
            print(f"      View As       {sizes.summary(sized, note.attachment_view)}")
        print(f"    anchors in text {measured.anchors}")
        pending = write_native.needs_push(ref.pk)
        if pending is not None:
            print(f"    upload          {'pending: iCloud has not got the latest change' if pending else 'done'}")
        marked = write_native.marked_tags(measured.hashtags)
        if marked:
            print(f"    WARNING         {tags.phrase(marked)} marked for deletion: the tag")
            print("                    is in the text but drops out of the Tags list.")
            print("                    Delete it in the note and press Undo to revive it.")

        if measured.note_links:
            print()
            print("  internal note-links, which read carries as placeholders and edit")
            print("  puts back natively:")
            for att in note.attachments:
                if att.is_note_link:
                    print(f"    -> {att.alt_text!r}  {att.target_note_uuid}")

        found = tags.located(store, note)
        if found:
            print()
            print("  tags, which body of note returns as a line break:")
            for tag in found:
                where = (
                    f"at character {tag.position}"
                    if tag.anchored
                    else "row only, no longer in the text"
                )
                print(f"    {tag.name}  {where}")

        risky = sizes.at_risk(sized, note.attachment_view)
        if risky:
            print()
            print(f"  View As sizes, which a paste brings back "
                  f"{note.attachment_view.capitalize()} and edit puts back natively:")
            for item in risky:
                print(f"    {item.kind:<13} at character {item.position:<6} "
                      f"{item.size.capitalize()}")
            print(f"  `--finish ui` and create refuse unless {sizes.ALLOW}.")

        orphans = measured.attachments - measured.referenced_attachments
        if orphans > 0:
            print()
            print(
                f"  {orphans} attachment row(s) survive in the database with no "
                f"anchor left in the text."
            )
            print(
                "  They are leftovers, not content, and are not counted when "
                "checking a write for loss."
            )

        if cls.primary in (Risk.LOCKED, Risk.SHARED):
            print()
            print("  notekit will not write to this note.")
    return 0


def cmd_read(args) -> int:
    if getattr(args, "format", "native") == "native":
        return _read_native(args)
    out = Path(args.out)
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        folders = store.folders()
        measured = oracle.measure(store, note)
        cls = classify(note)

        if out.exists() and any(out.iterdir()) and not args.force:
            return _die(f"{out} is not empty. Use --force to overwrite.")

        body_path = out / "_body-raw.html"
        osa.dump_body(ref.applescript_id, body_path)
        raw = body_path.read_text(encoding="utf-8", errors="replace")

        if not raw.strip() and not osa.is_genuinely_empty(ref.applescript_id):
            body_path.unlink(missing_ok=True)
            return _die(
                "the note read back empty but is not empty in the app. "
                "Refusing to write a working set from a failed read."
            )

        meta = {
            "id": ref.applescript_id,
            "pk": note.pk,
            "title": note.title,
            "folder": store.folder_path(folders, note.folder_pk),
            "created": _ts(note.created),
            "modified": _ts(note.modified),
            "class": cls.primary.value,
            "write_path": cls.path.value,
            "oracle": json.loads(measured.to_json()),
            # Each image's and link preview's View As size, which body.html
            # cannot carry; `create --path paste` refuses on them.
            "sizes": [asdict(s) for s in sizes.located_in(store, note)],
        }
        inventory = [
            {
                "kind": (
                    "note-link"
                    if a.is_note_link
                    else "hashtag"
                    if a.is_hashtag
                    else "image"
                    if a.is_image
                    else "link-preview"
                    if a.is_url_preview
                    else "table"
                    if a.is_table
                    else "other"
                ),
                "title": a.title or a.alt_text,
                "url": a.url,
                "target": a.target_note_uuid,
                "uti": a.uti or a.inline_uti,
            }
            for a in note.attachments
            if not a.is_hashtag and not a.is_note_link
        ]
        # The body read holds a bare <br> where each tag was. Put a placeholder
        # there instead, located by lining the body up with the note text, so
        # the working set can keep, move or delete a tag on purpose.
        found = tags.located(store, note)
        found_chips = chips.located(store, note)
        placed = tags.place_in_note(store, note, raw)
        # A tag's name and where it sits, by UTF-16 offset into the note text,
        # and whether body.html carries it.
        inventory += [
            {
                "kind": "hashtag",
                "name": tag.name,
                "title": tag.name,
                "position": tag.position,
                "anchored": tag.anchored,
                "placed": tag.identifier in placed.placed,
                "identifier": tag.identifier,
                "uti": protobuf.INLINE_HASHTAG,
            }
            for tag in found
        ]
        # The same for each note-link chip: where it sits, the note it opens,
        # and whether body.html carries it as <img data-notekit-link>.
        inventory += [
            {
                "kind": "note-link",
                "title": chip.title,
                "target": chip.target,
                "position": chip.position,
                "anchored": chip.anchored,
                "placed": chip.identifier in placed.placed,
                "identifier": chip.identifier,
                "uti": "com.apple.notes.inlinetextattachment.link",
            }
            for chip in found_chips
        ]
        result = dcmp.write_working_set(out, placed.body, meta, inventory)
        body_path.unlink(missing_ok=True)
        # Each image's size on its placeholder when it is not the note's
        # setting, so the working set says it and can change it.
        marked_body, size_marked = sizes.annotate(
            (out / "body.html").read_text(encoding="utf-8"), meta["sizes"] and
            [sizes.Sized(**s) for s in meta["sizes"]], note.attachment_view)
        if size_marked:
            (out / "body.html").write_text(marked_body, encoding="utf-8")
            meta["size_attributes"] = True
            meta["attachment_view"] = note.attachment_view
            (out / "meta.json").write_text(
                json.dumps(meta, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    print(f"  wrote {out}")
    print(f"    body.html         {len(result.body):,} bytes")
    print(f"    media/            {len(result.media)} file(s), "
          f"{result.inline_bytes_removed:,} bytes moved out of the body")
    print(f"    attachments.json  {len(inventory)} entries")
    anchored = [t for t in found if t.anchored]
    if anchored:
        n = sum(1 for t in anchored if t.identifier in placed.placed)
        print(f"    tags              {n} of {len(anchored)} "
              f"placed as <img data-notekit-tag>")
    linked = [c for c in found_chips if c.anchored]
    if linked:
        n = sum(1 for c in linked if c.identifier in placed.placed)
        print(f"    note-links        {n} of {len(linked)} "
              f"placed as <img data-notekit-link>")
    print()
    print(f"  original body was {len(raw):,} bytes")
    if result.media:
        print("  edit body.html; the placeholders restore the images exactly")
    sized_marks = [s for s in meta["sizes"] if s["kind"] == "image"
                   and s["size"] != note.attachment_view] if size_marked else []
    if sized_marks:
        print(f"  {len(sized_marks)} image placeholder(s) carry {sizes.ATTR}; keep it to keep")
        print("  the size, change it to change it. edit puts sizes back natively")
    if (anchored or linked) and placed.failure:
        print(f"  the tags and note-links could not be placed: {placed.failure}")
        print("  so this working set cannot carry them, and edit will refuse.")
    elif anchored or linked:
        print("  keep, move or delete a tag or note-link placeholder; edit writes")
        print("  them back natively, with Notes.app left open")
    if cls.path is not WritePath.HEADLESS:
        print()
        print(f"  note class is {cls.primary.value}: {cls.reason}")
    return 0


def cmd_edit(args) -> int:
    from . import native_ws

    src = Path(args.from_dir)
    if args.path == "native":
        if (src / "body.html").exists() and not native_ws.is_working_set(src):
            return _die(f"{src} is an HTML working set, which the native path, the "
                        "default, cannot take. Read the note again without --format "
                        "html, or pass --path headless or --path paste.", 2)
        return _edit_native(args)
    if native_ws.is_working_set(src) and not (src / "body.html").exists():
        return _die(f"{src} is a native working set: edit it with --path native", 2)
    if not (src / "body.html").exists():
        return _die(f"{src} does not look like a working set, no body.html")
    finish = _finish(args)
    if finish is None:
        return _die("--finish and --tags disagree; --tags is an alias, give one")
    if _touches_tags(args.note, src):
        if finish == "native":
            return _edit_tagged(args, args.path, wtags.NativeFinish())
        if _touches_chips(args.note, src):
            return _die("--finish ui cannot put note-link chips back; only the "
                        "native finish can. Leave out --finish.", 2)
        if not tags.typing_enabled():
            return _refuse_typing_off(args.note)
        return _edit_tagged(args, args.path, wtags.TypedTags())
    if args.path == "paste":
        # Sizes to put back after the paste: the native finisher does it, the
        # same way it does tags. Through the UI it is not built yet, and
        # `_edit_via_paste` refuses.
        if finish == "native" and not args.allow_size_loss and _sizes_to_finish(args.note, src):
            return _edit_tagged(args, args.path, wtags.NativeFinish())
        return _edit_via_paste(args)

    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        new_body = dcmp.read_working_set(src)
        plan = whl.plan_write(
            store, note, new_body, allow_link_loss=args.allow_link_loss
        )

    print()
    for line in plan.describe():
        print(f"  {line}")
    print()

    before_len = plan.before.text_length
    print(f"  text      {before_len:,} characters currently in the note")
    print(f"  body      {len(plan.body):,} bytes would be written")
    print()

    if not plan.allowed:
        print("  REFUSED")
        for reason in plan.refusals:
            print(f"    - {reason}")
        print()
        print("  Nothing was written.")
        return 2

    if not args.apply:
        print("  dry run, nothing written. Re-run with --apply to write.")
        return 0

    with Store() as store:
        snap = snapshot.take(store, ref.pk, label="edit")
    print(f"  snapshot  {snap}")

    whl.apply_write(ref.applescript_id, plan.body, Path("/tmp/notekit-write.html"))
    after, settled = snapshot.wait_for_settle(ref.pk, plan.before)

    regressions = plan.before.regressions(after)
    print()
    if not settled:
        print("  written, but NOT yet verified")
        print("    The database has not caught up, which Notes can defer for")
        print("    minutes. Re-run `notekit inspect` shortly to confirm.")
        print(f"    Snapshot kept at {snap}")
        return 0
    if regressions:
        print("  REGRESSION DETECTED, rolling back:")
        for line in regressions:
            print(f"    - {line}")
        missed = whl.rollback(ref.applescript_id, snap, Path("/tmp/notekit-write.html"))
        print(f"  rolled back from {snap}")
        if missed:
            print(f"  WARNING: {len(missed)} link(s) could not be located in the "
                  "snapshot body")
            print("    and are NOT in the restored note. The snapshot still")
            print(f"    holds them at {snap}/links.json")
        return 3

    print("  written and verified")
    for key, (was, now) in plan.before.diff(after).items():
        print(f"    {key}: {was} -> {now}")
    return 0


def _edit_via_paste(args) -> int:
    """The fallback path, for notes a body write would damage.

    Slower, takes over the screen for a few seconds and needs Accessibility
    permission, so it is not the default. It is the only route that carries
    images, tables and link previews through an edit.
    """
    src = Path(args.from_dir)
    if not (src / "body.html").exists():
        return _die(f"{src} does not look like a working set, no body.html")
    if not wpaste.bridge_available():
        return _die(
            wpaste.helpers.missing("notekit-bridge")
        )

    scratch = Path("/tmp/notekit-paste")
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        before = oracle.measure(store, note)
        sized = sizes.located_in(store, note)
        body = dcmp.read_working_set(src)
        body, missed = wpaste.prepare_body(store, ref.pk, body)
        # After the links are back, so their text still matches: AppKit's
        # conversion collapses a run of spaces to one.
        body = reconstruct.keep_space_runs(body)
        expected = wpaste.current_text(store, ref.pk)

    print(f"  note      p{ref.pk}  {note.title!r}")
    print("  path      paste (needs Accessibility, takes over the screen)")
    print(f"  links     {len(missed)} of the note's links could not be located")

    # Kept as a backstop. A tagged note is routed to `_edit_tagged` before it
    # gets here, and reaching this with tags would mean pasting a line break
    # over each one, which is how a paste edit once lost a note's tag.
    if before.hashtags or before.note_links_in_body:
        print()
        print("  REFUSED")
        if before.hashtags:
            print(f"    - tagged: {tags.refusal(before.hashtags)}")
        if before.note_links_in_body:
            print(f"    - linked: {before.note_links_in_body} note-link chip(s), which a")
            print("      paste replaces with line breaks. Leave out --finish ui.")
        print()
        print("  Nothing was written.")
        return 2

    if missed and not args.allow_link_loss:
        print()
        print("  REFUSED")
        print(f"    - {len(missed)} link(s) could not be located in the body, so")
        print("      pasting would delete them.")
        return 2

    want = sizes.wanted(src, sized, note.attachment_view)
    if want.needed(note.attachment_view) and not args.allow_size_loss:
        print()
        print("  REFUSED")
        print(f"    - {sizes.refusal_ui(want, note.attachment_view)}")
        print()
        print("  Nothing was written.")
        return 2

    try:
        summary = wpaste.convert_html_string(body, scratch)
    except wpaste.PasteError as exc:
        return _die(str(exc))

    print(f"  converts  {summary['length']:,} characters, "
          f"{summary['attachments_with_bytes']}/{summary['attachments']} "
          f"attachment(s) with bytes, {summary['links']} link(s), "
          f"{summary['table_cells']} table cell(s)")

    if summary["attachments"] and not summary["attachments_with_bytes"]:
        return _die(
            "the conversion produced attachments with no image data. Pasting "
            "would put empty boxes in the note."
        )

    if not args.apply:
        print()
        print("  dry run, nothing written. Re-run with --apply to paste.")
        return 0

    with Store() as store:
        snap = snapshot.take(store, ref.pk, label="paste")
    print(f"  snapshot  {snap}")
    print("  pasting, do not touch the keyboard for a few seconds")

    renewed = snapshot.attachment_ids(ref.pk)
    try:
        payload = wpaste.paste_into(ref.applescript_id, body, expected, scratch)
    except wpaste.PasteError as exc:
        print()
        print(f"  REFUSED BY THE TARGET CHECK: {exc}")
        print("  Nothing was pasted and the note is untouched.")
        return 2

    after, settled = snapshot.wait_for_settle(ref.pk, before, attachments=renewed)
    regressions = before.regressions(after)
    print()
    if not settled:
        print("  pasted, but NOT yet verified")
        print("    The database has not caught up, which Notes can defer for")
        print("    minutes. Re-run `notekit inspect` shortly to confirm.")
        print(f"    Snapshot kept at {snap}")
        return 0
    if regressions:
        print("  REGRESSION DETECTED, rolling back through the same path:")
        for line in regressions:
            print(f"    - {line}")
        try:
            missed = wpaste.rollback(ref.applescript_id, snap, scratch)
            print(f"  rolled back from {snap}")
            if missed:
                # Say it plainly. A rollback that quietly dropped links would be
                # the same silent loss this whole path exists to prevent.
                print(
                    f"  WARNING: {len(missed)} link(s) could not be located in "
                    "the snapshot body"
                )
                print("    and are NOT in the restored note. The snapshot still")
                print(f"    holds them at {snap}/links.json")
        except wpaste.PasteError as exc:
            print(f"  ROLLBACK FAILED: {exc}")
            print(f"  The snapshot is at {snap}. Restore it by hand.")
        return 3

    print("  pasted and verified")
    for key, (was, now) in before.diff(after).items():
        if key != "view_sizes":
            print(f"    {key}: {was} -> {now}")
    lost = sizes.changes(before.view_sizes, after.view_sizes)
    if lost:
        print(f"  View As sizes changed, as accepted with {sizes.ALLOW}:")
        for line in lost:
            print(f"    - {line}")
    if payload.get("pasteboard_restored"):
        print("    your clipboard was borrowed and handed back")
    return 0


def _finish(args) -> str | None:
    """How the write is finished: `native` (the default) or `ui`.

    `--tags` is the older spelling, kept as an alias: `typed` is `ui`. None when
    the two are both given and disagree.
    """
    alias = {"native": "native", "typed": "ui"}.get(getattr(args, "tags", None))
    chosen = getattr(args, "finish", None)
    if chosen and alias and chosen != alias:
        return None
    return chosen or alias or "native"


def _touches_tags(query: str, src: Path) -> bool:
    """Whether an edit has inline objects to carry: tags or note-link chips
    the note holds, or that the body adds. Both are finished the same way."""
    with Store() as store:
        ref = ids.resolve(store, query)
        measured = oracle.measure(store, store.note_by_pk(ref.pk))
    if measured.hashtags:
        return True
    body = (src / "body.html").read_text(encoding="utf-8", errors="replace")
    return bool(tags.placeholders_in(body)) or _touches_chips(query, src)


def _touches_chips(query: str, src: Path) -> bool:
    """Whether the note holds note-link chips, or the body adds some."""
    with Store() as store:
        ref = ids.resolve(store, query)
        if any(c.anchored for c in chips.located(store, store.note_by_pk(ref.pk))):
            return True
    body = (src / "body.html").read_text(encoding="utf-8", errors="replace")
    return bool(chips.placeholders_in(body))


def _refuse_typing_off(query: str) -> int:
    """Refuse `--finish ui` on tags while typing them back is switched off."""
    with Store() as store:
        ref = ids.resolve(store, query)
        note = store.note_by_pk(ref.pk)
        measured = oracle.measure(store, note)
    print(f"  note      p{ref.pk}  {note.title!r}")
    print()
    print("  REFUSED")
    if measured.hashtags:
        print(f"    - tagged: this note holds {len(measured.hashtags)} tag(s), "
              f"{tags.phrase(measured.hashtags)}.")
    else:
        print("    - the working set adds tags.")
    print("    - `--finish ui` asks for typing them back, which is built but")
    print("      switched off until its live test passes on this bridge.")
    print(f"    - Leave out `--finish` to write them natively, or set {tags.SWITCH}=1.")
    print()
    print("  Nothing was written.")
    return 2


def _edit_tagged(args, path: str, writer=None) -> int:
    """Edit a note with tags: write the body with markers, then put the tags in.

    The working set says which tags the note should end up with: a placeholder
    kept is a tag kept, a placeholder deleted is a tag removed on purpose. The
    result is checked against that, not against the before state, so a removal
    asked for is not reported as loss and one that was not asked for is.
    """
    writer = writer or wtags.TypedTags()
    src = Path(args.from_dir)
    scratch = Path("/tmp/notekit-paste")
    refusals: list[str] = []
    want = None
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        uuid = store.note_identifier(ref.pk)
        text_now = wpaste.current_text(store, ref.pk)
        body = dcmp.read_working_set(src)
        intent = tags.intent(body, tags.inventory(src), tags.located(store, note))
        current_chips = chips.located(store, note)
        chip_intent = chips.intent(body, chips.inventory(src), current_chips)
        if (chip_intent.intended or current_chips) and writer.name != "native":
            refusals.append("note-link chips can only be put back natively; "
                            "leave out --finish")
        if path == "paste":
            before = oracle.measure(store, note)
            body, missed = wpaste.prepare_body(store, ref.pk, body)
            expected = wpaste.current_text(store, ref.pk)
            if missed and not args.allow_link_loss:
                refusals.append(
                    f"{len(missed)} link(s) could not be located in the body, "
                    f"so pasting would delete them."
                )
            sized = sizes.located_in(store, note)
            if not args.allow_size_loss:
                want = sizes.wanted(src, sized, note.attachment_view)
                refusals += want.refusals
                if not want.needed(note.attachment_view):
                    want = None
                elif writer.name != "native":
                    refusals.append(sizes.refusal_ui(want, note.attachment_view))
        else:
            plan = whl.plan_write(
                store, note, body,
                allow_link_loss=args.allow_link_loss, tags_handled=True,
                links_handled=writer.name == "native",
            )
            before, body, expected = plan.before, plan.body, None
            refusals += plan.refusals

    print(f"  note      p{ref.pk}  {note.title!r}")
    parts = [name for name, on in (
        ("tags", intent.intended),
        ("note-links", chip_intent.intended),
        ("View As sizes", want),
    ) if on] or ["tags"]
    what = "the " + (parts[0] if len(parts) == 1 else
                     ", ".join(parts[:-1]) + " and " + parts[-1])
    if writer.name == "native":
        print(f"  path      {path}, then {what} are written natively "
              f"(Notes.app stays open and uploads it)")
    else:
        print(f"  path      {path}, then the tags are typed back "
              f"(needs Accessibility, takes over the screen)")
    if intent.intended or before.hashtags:
        _print_tag_intent(before.hashtags, intent)
    if chip_intent.intended or current_chips:
        lines = chips.describe(chip_intent, current_chips)
        print(f"  links     {lines[0]}")
        for line in lines[1:]:
            print(f"            {line}")
    if want:
        _print_size_intent(want, note.attachment_view)
    refusals += intent.refusals + chip_intent.refusals
    if intent.intended and writer.name == "typed" and not wpaste.bridge_available():
        refusals.append(
            "typing the tags back needs the bridge: "
            + wpaste.helpers.missing("notekit-bridge")
        )
    if not uuid:
        refusals.append("the note has no identifier to open it by")
    if refusals:
        print()
        print("  REFUSED")
        for reason in refusals:
            print(f"    - {reason}")
        print()
        print("  Nothing was written.")
        return 2

    marked = tags.mark(body)
    # After the links are back, so their text still matches: a run of spaces
    # would otherwise collapse to one on either path, which a no-op edit of
    # "Type: #hub  " measured.
    marked.body = reconstruct.keep_space_runs(marked.body)
    if path == "paste":
        try:
            summary = wpaste.convert_html_string(marked.body, scratch)
        except wpaste.PasteError as exc:
            return _die(str(exc))
        print(f"  converts  {summary['length']:,} characters, "
              f"{summary['attachments_with_bytes']}/{summary['attachments']} "
              f"attachment(s) with bytes, {summary['links']} link(s), "
              f"{summary['table_cells']} table cell(s)")
        if summary["attachments"] and not summary["attachments_with_bytes"]:
            return _die(
                "the conversion produced attachments with no image data. "
                "Pasting would put empty boxes in the note."
            )

    if not args.apply:
        print()
        print("  dry run, nothing written. Re-run with --apply to write.")
        return 0
    no_final_newline = bool(text_now) and not text_now.endswith("\n")
    if marked.marks or marked.links or want:
        try:
            writer.preflight(uuid, text_now)
        except wtags.TagWriteError as exc:
            print()
            print("  REFUSED")
            if writer.name == "native":
                print(f"    - the native write cannot run here: {exc}")
            else:
                print(f"    - the tags will need typing, and the note could not be "
                      f"put on screen: {exc}")
            print()
            print("  Nothing was written.")
            return 2
    return _commit_tagged(ref, uuid, path, marked, intent.intended, before,
                          "edit", expected, scratch, no_final_newline, writer, want,
                          chip_intent.intended)


def _sizes_to_finish(query: str, src: Path) -> bool:
    """Whether a paste edit leaves View As sizes to put back, or to refuse on."""
    with Store() as store:
        ref = ids.resolve(store, query)
        note = store.note_by_pk(ref.pk)
        want = sizes.wanted(src, sizes.located_in(store, note), note.attachment_view)
    return want.needed(note.attachment_view) or bool(want.refusals)


def _print_size_intent(want: "sizes.Wanted", follows: str) -> None:
    images = [s for s in want.images if s != follows]
    links = [s for s in want.links if s != follows]
    parts = [f"{n} image(s) {size.capitalize()}" for size, n in sorted(Counter(images).items())]
    parts += [f"{n} link preview(s) {size.capitalize()}" for size, n in sorted(Counter(links).items())]
    print(f"  sizes     set after the paste: {', '.join(parts)}; the rest at the "
          f"note's setting, {follows.capitalize()}")
    for line in want.changed:
        print(f"            changing {line} on purpose")


def _print_tag_intent(had: list[str], want: "tags.Intent") -> None:
    kept = tags.missing(want.intended, want.added)
    print(f"  tags      {len(had)} now, {len(want.intended)} after: "
          f"keeping {tags.phrase(kept)}")
    if want.removed:
        print(f"            removing {tags.phrase(want.removed)} on purpose")
    if want.added:
        print(f"            adding {tags.phrase(want.added)}")


def _commit_tagged(
    ref, uuid, path, marked, intended, before, label, expected, scratch,
    no_final_newline=False, writer=None, want=None, intended_links=None,
) -> int:
    """Snapshot, write the marked body, type the tags, verify, roll back."""
    with Store() as store:
        snap = snapshot.take(store, ref.pk, label=label)
    writer = writer or wtags.TypedTags()
    print(f"  snapshot  {snap}")
    if writer.name == "native":
        print("  writing, then finishing natively")
    else:
        print("  writing, then typing the tags; do not touch the keyboard")
    with writer.session():
        code = _write_and_type(
            ref, uuid, path, marked, intended, before, expected, scratch,
            no_final_newline, snap, writer, want, intended_links,
        )
        for line in writer.finish(ref.pk):
            print(f"  {line}")
        return code


def _write_and_type(
    ref, uuid, path, marked, intended, before, expected, scratch,
    no_final_newline, snap, writer, want=None, intended_links=None,
) -> int:
    objects = marked.marks + marked.links
    renewed = snapshot.attachment_ids(ref.pk) if path == "paste" else None
    try:
        if path == "paste":
            wpaste.paste_into(ref.applescript_id, marked.body, expected, scratch,
                              uuid=uuid)
        else:
            whl.apply_write(ref.applescript_id, marked.body,
                            Path("/tmp/notekit-write.html"))
    except wpaste.PasteError as exc:
        print()
        print(f"  REFUSED BY THE TARGET CHECK: {exc}")
        print("  Nothing was pasted and the note is untouched.")
        return 2
    written, write_settled = snapshot.wait_for_settle(ref.pk, before, attachments=renewed)
    if not objects and not write_settled:
        print()
        print("  written, but NOT yet verified")
        print("    The database has not caught up, which Notes can defer for")
        print("    minutes. Re-run `notekit inspect` shortly to confirm.")
        print(f"    Snapshot kept at {snap}")
        if want:
            print("  View As sizes were NOT put back: which image is which cannot be")
            print("  told until the database has the write. Set them again in Notes.")
            return 4
        return 0

    problems: list[str] = []
    typed_over = ""
    try:
        typed_over = writer.put(uuid, ref.pk, marked.marks, no_final_newline, want,
                                links=marked.links)
    except wtags.TagWriteError as exc:
        problems.append(f"finishing the write failed: {exc}")

    if not problems:
        expected_text = (
            wtags.expected_text(typed_over, objects, no_final_newline)
            if objects
            else None
        )
        outcome = wtags.verify(ref.pk, before, written, expected_text, intended,
                               intended_links)
        print()
        if not outcome.settled:
            print("  written and typed, but NOT yet verified")
            print("    The database has not caught up, which Notes can defer for")
            print("    minutes. Re-run `notekit inspect` shortly to confirm.")
            print(f"    Snapshot kept at {snap}")
            return 0
        problems = outcome.problems + writer.check(ref.pk)

    if problems:
        print()
        print(f"  REGRESSION DETECTED, rolling back through the {path} path:")
        for line in problems:
            print(f"    - {line}")
        left = wtags.rollback(ref.applescript_id, uuid, ref.pk, snap, path, scratch,
                              writer)
        if left:
            print(f"  ROLLBACK INCOMPLETE. The snapshot is at {snap}.")
            for line in left:
                print(f"    - {line}")
        else:
            print(f"  rolled back from {snap}, text and tags verified")
        return 3

    writer.committed(ref.pk)
    done = "tags typed back" if writer.name != "native" else (
        "finished natively" if want or marked.links else "tags written natively")
    print(f"  written, {done}, and verified")
    if marked.marks or before.hashtags:
        print(f"    tags: {tags.phrase(outcome.after.hashtags)}")
    if marked.links or before.note_links_in_body:
        print(f"    note-links: {outcome.after.note_links_in_body} in the text")
    for key, (was, now) in before.diff(outcome.after).items():
        if key not in ("hashtags", "view_sizes", "note_link_targets"):
            print(f"    {key}: {was} -> {now}")
    if want:
        wrong = writer.size_report(ref.pk, want)
        if wrong:
            print("  View As sizes NOT as asked. The text, tags and images are intact,")
            print("  so nothing was rolled back; set these again in Notes:")
            for line in wrong:
                print(f"    - {line}")
            return 4
        print(f"    View As: {len(writer.sized)} size(s) set natively and verified")
    return 0


def cmd_move(args) -> int:
    """Moving never touches the body, so it is allowed on every note.

    Measured: a note carrying a live image and two links moved
    folders with links, images, anchors and text all unchanged.
    """
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        folders = store.folders()
        here = store.folder_path(folders, note.folder_pk)
        target = ops.resolve_folder(store, args.to)
        before = oracle.measure(store, note)
        note_uuid = (store.note_identifier(ref.pk) or "").upper()

    print(f"  note      p{ref.pk}  {note.title!r}")
    print(f"  from      {here}")
    print(f"  to        {target.path}")
    if before.hashtags:
        print(f"  tags      {tags.phrase(before.hashtags)}: Notes marks a tag no other note")
        print("            holds for deletion when it moves a note, and notekit takes")
        print("            the mark off straight after")
    if here == target.path:
        print("\n  already there, nothing to do.")
        return 0
    if not args.apply:
        print("\n  dry run, nothing moved. Re-run with --apply.")
        return 0

    ops.move(ref.applescript_id, target.name)
    time.sleep(2.0)
    # Ask the app where the note is, not the database. The database can lag a
    # move by minutes, and reporting the old folder would look like a failure.
    now = osa.note_facts(ref.applescript_id)["folder_name"]
    with Store() as store:
        note = store.note_by_pk(ref.pk)
        after = oracle.measure(store, note)

    regressions = before.regressions(after)
    if regressions:
        print("\n  REGRESSION after move:")
        for line in regressions:
            print(f"    - {line}")
        return 3
    print(f"\n  moved, now in {now}, content unchanged")
    if not before.hashtags:
        return 0
    lines = wtags.revive_after_move(ref.pk, note_uuid)
    for line in lines:
        print(f"  {line}")
    return 1 if any(line.startswith("WARNING") for line in lines) else 0


def cmd_trash(args) -> int:
    """Moves the note to Recently Deleted. There is no permanent delete here."""
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        folders = store.folders()
        measured = oracle.measure(store, note)

    print(f"  note      p{ref.pk}  {note.title!r}")
    print(f"  folder    {store.folder_path(folders, note.folder_pk)}")
    print(f"  contents  {measured.text_length:,} characters, "
          f"{measured.attachments} attachment(s), "
          f"{measured.note_links} note-link(s)")
    print()
    print("  trash moves the note to Recently Deleted, where it stays for 30")
    print("  days. Nothing here deletes permanently.")
    if not args.apply:
        print("\n  dry run, nothing trashed. Re-run with --apply.")
        return 0

    with Store() as store:
        snap = snapshot.take(store, ref.pk, label="trash")
    print(f"\n  snapshot  {snap}")
    ops.trash(ref.applescript_id)
    time.sleep(2.0)

    # Confirmed against the app, not the database. Notes defers the write: a
    # trash was still absent from the database two minutes later while
    # AppleScript already reported the note in Recently Deleted.
    where = osa.note_facts(ref.applescript_id)["folder_name"]
    if where == "Recently Deleted":
        print("  trashed, now in Recently Deleted and recoverable")
        return 0
    print(f"  could not confirm the trash; the app reports the note in {where!r}")
    return 3


def _create_via_paste(args) -> int:
    """Create a note from a working set, images and all.

    A `set body` write cannot build an attachment, in any spelling. Not from a
    base64 data URI, which `cmd_create` refuses outright, and not from a `cid:`
    reference either: that positions the object character exactly where you ask,
    binds it to nothing and orphans the attachment row, so the note looks right
    and the image is invisible.

    So a note with images has to be pasted. This creates a stub carrying only the
    title line, pastes the real body into it, and trashes the stub if the paste
    does not happen, because a half-made note left behind is worse than no note.
    """
    src_dir = Path(args.from_file)
    if not (src_dir / "body.html").exists():
        return _die(f"{src_dir} does not look like a working set, no body.html")
    if not wpaste.bridge_available():
        return _die(
            wpaste.helpers.missing("notekit-bridge")
        )

    scratch = Path("/tmp/notekit-paste")
    carried = tags.in_working_set(src_dir)
    if carried:
        return _refuse_tagged_source(carried)
    sized = sizes.in_working_set(src_dir)
    if sizes.at_risk(sized) and not args.allow_size_loss:
        print("  REFUSED")
        print(f"    - {sizes.refusal(sized, source='the note this working set came from has')}")
        print()
        print("  Nothing was created.")
        return 2
    body = reconstruct.keep_space_runs(dcmp.read_working_set(src_dir))
    first = _first_line(body)

    with Store() as store:
        target = ops.resolve_folder(store, args.folder)
        existing = {n.title for n in store.live_notes()}

    print(f"  folder    {target.path}")
    print(f"  title     {first!r}  (Notes takes it from the first line)")
    print("  path      paste (needs Accessibility, takes over the screen)")
    print(f"  body      {len(body):,} bytes recomposed from the working set")
    if first in existing:
        print(f"  note      a note titled {first!r} already exists elsewhere")

    try:
        summary = wpaste.convert_html_string(body, scratch)
    except wpaste.PasteError as exc:
        return _die(str(exc))

    print(f"  converts  {summary['length']:,} characters, "
          f"{summary['attachments_with_bytes']}/{summary['attachments']} "
          f"attachment(s) with bytes, {summary['links']} link(s), "
          f"{summary['table_cells']} table cell(s)")

    if summary["attachments"] and not summary["attachments_with_bytes"]:
        return _die(
            "the conversion produced attachments with no image data. Pasting "
            "would put empty boxes in the note."
        )

    if not args.apply:
        print("\n  dry run, nothing created. Re-run with --apply.")
        return 0

    stub = scratch / "create-stub.html"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(f"<div>{first}</div>", encoding="utf-8")
    note_id = ops.create(target.name, str(stub))
    time.sleep(2.5)

    pk = ids.parse_id(note_id)
    with Store() as store:
        expected = wpaste.current_text(store, pk)
        uuid = store.note_identifier(pk) if pk else None
        stub_measured = oracle.measure_pk(store, pk) if pk else None
    print(f"  created   {note_id}")
    print("  pasting, do not touch the keyboard for a few seconds")

    try:
        # By URL, which moves the main window to the note. `show note id` was
        # seen to open a note in a window of its own, and those piled up.
        wpaste.paste_into(note_id, body, expected, scratch, uuid=uuid)
    except wpaste.PasteError as exc:
        print()
        print(f"  PASTE FAILED: {exc}")
        # Leaving a stub behind would be a note that looks created and holds
        # nothing but its own title.
        try:
            ops.trash(note_id)
            print("  the empty stub was trashed, so nothing was left behind")
        except Exception:  # noqa: BLE001
            print(f"  could not trash the stub, remove {note_id} by hand")
        return 2

    # Wait for the paste to reach the database, as edit does, rather than for
    # a fixed time: with large images Notes was seen to hold the paste back for
    # minutes, and a fixed 2.5 seconds then read the stub alone
    # and called it a failure.
    if stub_measured is None:
        print("  created, but the database has not caught up yet")
        return 0
    after, settled = snapshot.wait_for_settle(pk, stub_measured, timeout=60)
    if not settled:
        print()
        print("  created and pasted, but NOT yet verified")
        print("    The database has not caught up, which Notes can defer for")
        print(f"    minutes. Re-run `notekit inspect p{pk}` shortly to confirm.")
        return 0
    print()
    print(f"  created and verified  {after.text_length:,} characters, "
          f"{after.referenced_images} image(s) anchored, "
          f"{after.url_previews} preview(s)")
    if summary["attachments_with_bytes"] and not after.referenced_images:
        print("  WARNING: the conversion carried images but none are anchored")
        return 3
    return 0


def cmd_create(args) -> int:
    if args.path == "paste":
        return _create_via_paste(args)
    if args.path == "native":
        return _create_native(args)

    source = Path(args.from_file)
    if not source.exists():
        return _die(f"{source} does not exist")
    # A working set's body.html is an HTML file too, and it holds a line break
    # where each of the source note's tags was.
    carried = tags.in_working_set(source if source.is_dir() else source.parent)
    if carried:
        return _refuse_tagged_source(carried)
    body = source.read_text(encoding="utf-8")

    if "data:image/" in body:
        return _die(
            "the source contains an inline base64 image. A set body write turns "
            "images into unrenderable attachments, so this would create a note "
            "with a broken image. Remove it, or add it afterwards in Notes."
        )

    with Store() as store:
        target = ops.resolve_folder(store, args.folder)
        existing = {n.title for n in store.live_notes()}

    first = _first_line(body)
    print(f"  folder    {target.path}")
    print(f"  title     {first!r}  (Notes takes it from the first line)")
    print(f"  body      {len(body):,} bytes")
    print("  WARNING   Notes gives text made from HTML fixed font sizes, so this note")
    print("            will not match one typed in Notes. The native path, the default,")
    print("            takes note.txt and uses Notes' own sizes.")
    if first in existing:
        print(f"  note      a note titled {first!r} already exists elsewhere")
    if not args.apply:
        print("\n  dry run, nothing created. Re-run with --apply.")
        return 0

    note_id = ops.create(target.name, str(source))
    time.sleep(2.5)
    with Store() as store:
        pk = ids.parse_id(note_id)
        note = store.note_by_pk(pk) if pk else None
        if note is None:
            return _die("created the note but could not find it afterwards")
        measured = oracle.measure(store, note)
    print(f"\n  created   {note_id}")
    print(f"  verified  {measured.text_length:,} characters stored")
    return 0


def _plan_and_report(store, note, new_body, allow_link_loss):
    """Shared front end for every command that rewrites a body."""
    plan = whl.plan_write(store, note, new_body, allow_link_loss=allow_link_loss)
    print()
    for line in plan.describe():
        print(f"  {line}")
    print()
    return plan


def _commit(ref, plan, label: str) -> int:
    """Snapshot, write, settle, verify, roll back on regression."""
    with Store() as store:
        snap = snapshot.take(store, ref.pk, label=label)
    print(f"  snapshot  {snap}")

    whl.apply_write(ref.applescript_id, plan.body, Path("/tmp/notekit-write.html"))
    after, settled = snapshot.wait_for_settle(ref.pk, plan.before)

    regressions = plan.before.regressions(after)
    print()
    if not settled:
        print("  written, but NOT yet verified")
        print("    The database has not caught up, which Notes can defer for")
        print("    minutes. Re-run `notekit inspect` shortly to confirm.")
        print(f"    Snapshot kept at {snap}")
        return 0
    if regressions:
        print("  REGRESSION DETECTED, rolling back:")
        for line in regressions:
            print(f"    - {line}")
        missed = whl.rollback(ref.applescript_id, snap, Path("/tmp/notekit-write.html"))
        print(f"  rolled back from {snap}")
        if missed:
            print(f"  WARNING: {len(missed)} link(s) could not be located in the "
                  "snapshot body")
            print("    and are NOT in the restored note. The snapshot still")
            print(f"    holds them at {snap}/links.json")
        return 3
    print("  written and verified")
    for key, (was, now) in plan.before.diff(after).items():
        print(f"    {key}: {was} -> {now}")
    return 0


def _refuse_tagged_source(names: list[str]) -> int:
    """Refuse to create a note from a working set whose source carried tags."""
    print("  REFUSED")
    print(
        f"    - tagged: the working set comes from a note with "
        f"{len(names)} tag(s), {tags.phrase(names)}."
    )
    print("      Its body.html holds a line break where each tag was, so the new")
    print("      note would have line breaks instead of tags.")
    print()
    print("  Nothing was created.")
    return 2


def _refuse(plan) -> int:
    print("  REFUSED")
    for reason in plan.refusals:
        print(f"    - {reason}")
    print()
    print("  Nothing was written.")
    return 2


def cmd_append(args) -> int:
    """Append without the read-modify-write that destroys links.

    The usual implementation is `set body of n to (body of n) & "..."`, which
    reads a body with no anchors in it and writes that back, deleting every link
    in the note. Here the links are restored from the database first, so the
    single write carries them.
    """
    images = getattr(args, "image", None) or []
    if images and args.path != "native":
        return _die("--image needs the native path: only the native path adds an image "
                    "without rewriting the note", 2)
    if not args.from_file and not images:
        return _die("give --from with the text to add, or --image", 2)
    addition = Path(args.from_file).read_text(encoding="utf-8") if args.from_file else ""
    if args.path == "native":
        return _append_native(args, addition)
    if "data:image/" in addition:
        return _die(
            "the addition contains an inline base64 image, which a set body "
            "write cannot store. Add it in Notes instead."
        )

    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        body_path = Path("/tmp/notekit-append-src.html")
        osa.dump_body(ref.applescript_id, body_path)
        current = body_path.read_text(encoding="utf-8", errors="replace")
        if not current.strip() and not osa.is_genuinely_empty(ref.applescript_id):
            return _die(
                "the note read back empty but is not empty in the app. "
                "Refusing to append to a failed read."
            )
        plan = _plan_and_report(
            store, note, current + addition, args.allow_link_loss
        )

    print(f"  adding    {len(addition):,} bytes to the end")
    if not plan.allowed:
        return _refuse(plan)
    if not args.apply:
        print("\n  dry run, nothing written. Re-run with --apply.")
        return 0
    return _commit(ref, plan, "append")


def _append_native(args, addition: str) -> int:
    """Append text and links through Notes' own model layer.

    Nothing already in the note is rewritten, so this works on notes a body
    write cannot touch: images, tables, note-links, tags and checklists stay
    exactly as they are. Locked and shared notes are still refused.
    """
    from . import native_text

    images = [Path(p).expanduser().resolve() for p in (getattr(args, "image", None) or [])]
    for path in images:
        if not path.is_file():
            return _die(f"{path} is not a file", 2)
    try:
        runs = native_text.runs_from_html(addition) if addition.strip() else []
    except native_text.NativeTextError as exc:
        return _die(str(exc), 2)
    if images:
        # Each image on a line of its own, after the text.
        if runs and not runs[-1].text.endswith("\n"):
            runs.append(native_text.Run("\n", style="body"))
        try:
            runs += native_text.image_runs([str(p) for p in images])
        except native_text.NativeTextError as exc:
            return _die(str(exc), 2)
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        blob = store.body_blob(ref.pk) or b""
        text = protobuf.note_text(blob)
        links = protobuf.links(blob)
    cls = _native_facts(ref, note)
    try:
        plan = native_text.plan_append(text, links, runs)
    except native_text.NativeTextError as exc:
        return _die(str(exc), 2)

    added = plan.added
    n_links = sum(1 for r in runs if r.link)
    _native_header(ref, note, cls)
    print(f"  adding    {native_text.utf16_len(added):,} characters, "
          f"{added.count(chr(10)) + (0 if added.startswith(chr(10)) else 1)} line(s), "
          f"{n_links} link(s), at the end")
    for path in images:
        print(f"  image     {path.name}, {path.stat().st_size:,} bytes, on a line of its own")
    return _native_text_write(args, ref, cls, plan, "append",
                              "appended natively and verified: the text exactly as "
                              "planned, every\n  paragraph's style and every link kept")


def _native_facts(ref, note):
    """The note's class, with locked and shared read from Notes when it can."""
    locked = shared = False
    try:
        facts = osa.note_facts(ref.applescript_id)
        locked, shared = facts["locked"], facts["shared"]
    except Exception:  # noqa: BLE001
        pass
    return classify(note, locked=locked, shared=shared)


def _native_header(ref, note, cls) -> None:
    print(f"  note      p{ref.pk}  {note.title!r}")
    print(f"  class     {cls.primary.value}")
    print("  path      native: through Notes' own model layer, with Notes.app left open;")
    print("            nothing the edit does not touch is rewritten")


def _native_text_write(args, ref, cls, plan, verb: str, done: str) -> int:
    """Refuse, dry-run or write a native text plan, and report it.

    A checklist is not refused here: the native path keeps every item's style
    and state, and ticks or adds items through Notes' own calls.
    """
    from . import native_text

    refusals = []
    for risk in (Risk.LOCKED, Risk.SHARED):
        if risk in cls.risks:
            refusals.append(f"{risk.value}: {RISK_REASONS[risk]}")
    if refusals:
        print("\n  REFUSED")
        for line in refusals:
            print(f"    - {line}")
        print("\n  Nothing was written.")
        return 2
    if not args.apply:
        print("\n  dry run, nothing written. Re-run with --apply.")
        return 0

    with Store() as store:
        snap = snapshot.take(store, ref.pk, verb)
    try:
        outcome = native_text.write(ref.pk, plan)
    except (native_text.NativeTextError, write_native.NativeError) as exc:
        print(f"\n  REFUSED: {exc}")
        print("  Nothing was written.")
        return 2
    print()
    if not outcome.ok:
        print("  REGRESSION DETECTED, rolled back")
        for line in outcome.problems:
            print(f"    - {line}")
        for line in outcome.lines:
            print(f"  {line}")
        print(f"  snapshot  {snap}")
        return 3
    print(f"  {done}")
    for line in outcome.lines + native_text.await_upload(ref.pk):
        print(f"  {line}")
    return 0


def _read_native(args) -> int:
    """A native working set: note.txt and meta.json."""
    from . import native_ws

    out = Path(args.out)
    if out.exists() and any(out.iterdir()) and not args.force:
        return _die(f"{out} is not empty. Use --force to overwrite.")
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        blob = store.body_blob(ref.pk)
        identifier = (store.note_identifier(ref.pk) or "").upper()
    cls = _native_facts(ref, note)
    if Risk.LOCKED in cls.risks or not blob:
        return _die("this note is locked, or its body could not be read; "
                    "a native working set needs its text", 2)
    try:
        state = native_ws.write_working_set(out, note, identifier, blob)
    except native_ws.FormatError as exc:
        return _die(f"cannot write a native working set: {exc}", 2)
    kinds: dict[str, int] = {}
    for _n, _ident, _uti, kind in state.attachments:
        kinds[kind] = kinds.get(kind, 0) + 1
    print(f"  note      p{ref.pk}  {note.title!r}")
    print(f"  wrote     {out / native_ws.NOTE_TXT}")
    print(f"            {out / native_ws.META_JSON}")
    lines = state.text.count("\n") + 1
    links = len({u for u in state.urls if u})
    print(f"  text      {lines} line(s), {links} link target(s)")
    if kinds:
        print("  tokens    " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))
        print("            each must stay once, in order; the text around it can change")
    if state.checks:
        items = [c for c in state.checks if c is not None]
        print(f"  checklist {len(items)} item(s), {sum(items)} ticked: `- [ ] ` and `- [x] `")
        print("            at a line's start; tick, untick, add or delete items")
    return 0


def _edit_native(args) -> int:
    """Write an edited note.txt back through Notes' own model layer."""
    from . import native_text, native_ws

    src = Path(args.from_dir)
    try:
        meta, parsed = native_ws.read_working_set(src)
    except (native_ws.FormatError, ValueError) as exc:
        return _die(str(exc), 2)
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        blob = store.body_blob(ref.pk) or b""
        identifier = (store.note_identifier(ref.pk) or "").upper()
    if meta.get("identifier") != identifier:
        return _die("this working set was read from another note", 2)
    try:
        state = native_ws.note_state(blob)
    except native_ws.FormatError as exc:
        return _die(f"cannot read the note natively: {exc}", 2)
    if (native_text.sha256(state.text) != meta.get("text_sha256")
            or ("checks" in meta and (meta["checks"] or []) != (state.checks or []))):
        return _die("the note changed since this working set was read. Read it again "
                    "and redo the edit there; nothing was written.", 2)
    # A new image's path is read from the working set first, then as given.
    parsed.objects = [
        str(src / o) if isinstance(o, str) and not Path(o).expanduser().is_absolute()
        and (src / o).is_file() else o
        for o in parsed.objects]
    try:
        plan = native_ws.plan_edit(state, parsed)
    except native_ws.FormatError as exc:
        return _die(str(exc), 2)
    cls = _native_facts(ref, note)
    _native_header(ref, note, cls)
    if not plan.ops:
        print("  change    none: note.txt holds the note as it is")
        return 0
    added = sum(b - a for a, b in plan.new_ranges)
    removed = sum(b - a for a, b in plan.old_ranges)
    link_ops = sum(1 for op in plan.ops if op["op"] == "link")
    old_title = state.text.split("\n", 1)[0]
    new_title = plan.after_text.split("\n", 1)[0]
    ticks = [op for op in plan.ops if op["op"] == "todo"]
    print(f"  change    {added:,} character(s) in, {removed:,} out, in "
          f"{sum(1 for op in plan.ops if op['op'] == 'replace')} place(s); "
          f"{link_ops} link change(s) on kept text")
    restyles = [op for op in plan.ops if op["op"] == "restyle"]
    if ticks:
        print(f"  checklist {sum(1 for t in ticks if t['done'])} item(s) ticked, "
              f"{sum(1 for t in ticks if not t['done'])} unticked")
    if restyles:
        print(f"  checklist {sum(1 for r in restyles if r['style'] != 'body')} line(s) "
              f"made items, {sum(1 for r in restyles if r['style'] == 'body')} item(s) "
              "made body text")
    if plan.images_added or plan.images_removed:
        print(f"  images    {plan.images_added} added, {plan.images_removed} taken out "
              "(marked for deletion, as Notes marks one)")
    if old_title != new_title:
        print(f"  title     {old_title!r} -> {new_title!r}")
    return _native_text_write(args, ref, cls, plan, "edit",
                              "edited natively and verified: the text exactly as "
                              "planned, every kept\n  paragraph's style, every token "
                              "and every link as planned")


def cmd_rename(args) -> int:
    """Rename by rewriting the first line, because `set name` does nothing.

    Measured: setting the `name` property returns success and has no
    effect. Notes derives the title from the first line of the body, so a rename
    is a body edit and carries every restriction that implies.
    """
    if getattr(args, "path", "native") == "native":
        return _rename_native(args)
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        body_path = Path("/tmp/notekit-rename-src.html")
        osa.dump_body(ref.applescript_id, body_path)
        current = body_path.read_text(encoding="utf-8", errors="replace")

        old = _first_line(current)
        new_body = _replace_first_text(current, args.title)
        if new_body is None:
            return _die("could not find a first line to rename in this note")

        print(f"  title     {old!r} -> {args.title!r}")
        plan = _plan_and_report(store, note, new_body, args.allow_link_loss)

    if not plan.allowed:
        return _refuse(plan)
    if not args.apply:
        print("  dry run, nothing written. Re-run with --apply.")
        return 0
    return _commit(ref, plan, "rename")


#: A source that opens with an HTML tag, whatever its file is called.
_LOOKS_LIKE_HTML = re.compile(
    r"\s*<(?:!doctype|html|head|body|div|p|h[1-6]|span|ul|ol|b|a)\b[^>]*>", re.IGNORECASE)


def _create_native(args) -> int:
    """A new note through Notes' own factory, from note.txt.

    The first line is the title, in Notes' title style; links and checklist
    items come in as note.txt writes them. No attachment token is allowed.
    """
    from . import native_text, native_ws

    source = Path(args.from_file)
    if source.is_dir():
        if not native_ws.is_working_set(source):
            return _die(f"{source} is not a native working set: give note.txt, or a "
                        "directory from read --format native", 2)
        source = source / native_ws.NOTE_TXT
    if not source.exists():
        return _die(f"{source} does not exist")
    content = source.read_text(encoding="utf-8")
    if source.suffix.lower() in (".html", ".htm") or _LOOKS_LIKE_HTML.match(content):
        # note.txt is plain text, so the tags would land in the note as written.
        return _die(f"{source} is HTML, and the native path, the default, takes "
                    "note.txt. Write the note as text, or pass --path headless.", 2)
    try:
        parsed = native_ws.parse(content)
        runs, text, checks = native_ws.create_runs(parsed)
    except native_ws.FormatError as exc:
        return _die(str(exc), 2)
    with Store() as store:
        target = ops.resolve_folder(store, args.folder)
        existing = {n.title for n in store.live_notes()}
    title = text.split("\n", 1)[0]
    items = [c for c in checks if c is not None]
    print(f"  folder    {target.path}")
    print(f"  title     {title!r}  (Notes takes it from the first line)")
    print("  path      native: Notes' own factory and model layer, with Notes.app left open")
    print(f"  body      {text.count(chr(10)) + 1} line(s), "
          f"{len({r.link for r in runs if r.link})} link target(s)"
          + (f", {len(items)} checklist item(s), {sum(items)} ticked" if items else ""))
    if title in existing:
        print(f"  note      a note titled {title!r} already exists elsewhere")
    if not args.apply:
        print("\n  dry run, nothing written. Re-run with --apply.")
        return 0
    try:
        created = native_text.create(target.pk, runs, text, checks)
    except (native_text.NativeTextError, write_native.NativeError) as exc:
        print(f"\n  REFUSED: {exc}")
        print("  Nothing was written.")
        return 2
    print()
    if not created.ok:
        print("  REGRESSION DETECTED")
        for line in created.problems:
            print(f"    - {line}")
        for line in created.lines:
            print(f"  {line}")
        return 3
    print(f"  created natively and verified: p{created.pk}, the text, links and items")
    print("  exactly as planned, the title from its first line")
    for line in created.lines + native_text.await_upload(created.pk):
        print(f"  {line}")
    return 0


def _rename_native(args) -> int:
    """A rename as an edit of the first line, through Notes' own model layer.

    Notes derives the title from the first line on its own once the edit is
    saved, and the rest of the note is not touched.
    """
    from . import native_ws

    title = args.title
    if not title.strip() or "\n" in title or native_ws.OBJ in title:
        return _die("a title is one line of text", 2)
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        blob = store.body_blob(ref.pk) or b""
    try:
        state = native_ws.note_state(blob)
    except native_ws.FormatError as exc:
        return _die(f"cannot read the note natively: {exc}", 2)
    first, sep, rest = state.text.partition("\n")
    if native_ws.OBJ in first or any(state.urls[: len(first)]):
        return _die("the first line holds a link or an attachment, which a rename "
                    "would take off. Edit it on the native path, the default, "
                    "instead.", 2)
    new_text = title + sep + rest
    new_urls = [None] * len(title) + state.urls[len(first):]
    try:
        plan = native_ws.plan_text(state.text, state.urls, new_text, new_urls)
    except native_ws.FormatError as exc:
        return _die(str(exc), 2)
    cls = _native_facts(ref, note)
    _native_header(ref, note, cls)
    print(f"  title     {first!r} -> {title!r}")
    if not plan.ops:
        print("  change    none: the first line already says that")
        return 0
    return _native_text_write(args, ref, cls, plan, "rename",
                              "renamed natively and verified: the first line as asked, "
                              "the rest\n  of the note untouched")


def cmd_copy(args) -> int:
    with Store() as store:
        ref = ids.resolve(store, args.note)
        note = store.note_by_pk(ref.pk)
        target = ops.resolve_folder(store, args.to)
        measured = oracle.measure(store, note)

        blocked = []
        if measured.images or measured.tables or measured.url_previews:
            blocked.append(
                f"{measured.images} image(s), {measured.tables} table(s) and "
                f"{measured.url_previews} link preview(s) cannot be copied by a "
                f"body write"
            )
        if measured.note_links:
            blocked.append(
                f"{measured.note_links} internal note-link(s) cannot be written "
                f"back by any headless route"
            )
        if measured.hashtags:
            blocked.append(f"tagged: {tags.refusal(measured.hashtags)}")

        body_path = Path("/tmp/notekit-copy-src.html")
        osa.dump_body(ref.applescript_id, body_path)
        current = body_path.read_text(encoding="utf-8", errors="replace")
        blob = store.body_blob(ref.pk)
        links = protobuf.links(blob) if blob else []
        text = protobuf.note_text(blob) if blob else ""
        restored = reconstruct.restore_links(current, links, text)

    print(f"  source    p{ref.pk}  {note.title!r}")
    print(f"  to        {target.path}")
    print(f"  links     {len(links)} in the database, {restored.summary()}")
    if restored.missed and not args.allow_link_loss:
        blocked.append(
            f"{len(restored.missed)} link(s) could not be located in the body"
        )
    if blocked:
        print()
        print("  REFUSED")
        for reason in blocked:
            print(f"    - {reason}")
        return 2

    body = reconstruct.keep_space_runs(restored.body)
    if args.title:
        body = _replace_first_text(body, args.title) or body
    print(f"  title     {_first_line(body)!r}")
    if not args.apply:
        print("\n  dry run, nothing created. Re-run with --apply.")
        return 0

    out = Path("/tmp/notekit-copy-out.html")
    out.write_text(body, encoding="utf-8")
    note_id = ops.create(target.name, str(out))
    time.sleep(2.5)
    with Store() as store:
        pk = ids.parse_id(note_id)
        made = store.note_by_pk(pk) if pk else None
        if made is None:
            return _die("created the copy but could not find it afterwards")
        after = oracle.measure(store, made)
        blob = store.body_blob(pk)
        copied_links = len(protobuf.links(blob)) if blob else 0
    print(f"\n  created   {note_id}")
    print(f"  verified  {after.text_length:,} characters, {copied_links} link(s) "
          f"of the source's {len(links)}")
    return 0


def _replace_first_text(body: str, new_text: str) -> str | None:
    """Swap the first run of visible text, which is what Notes calls the title."""
    import html as html_module
    import re as re_module

    for match in re_module.finditer(r">([^<]+)<", body):
        if match.group(1).strip():
            start, end = match.start(1), match.end(1)
            return body[:start] + html_module.escape(new_text) + body[end:]
    return None


def _first_line(body: str) -> str:
    import html as html_module
    import re as re_module

    text = re_module.sub(r"<[^>]+>", "\n", body)
    for line in html_module.unescape(text).split("\n"):
        if line.strip():
            return line.strip()
    return "<untitled>"


# ---- wiring -----------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="notekit",
        description="Read and edit Apple Notes without silently losing links, "
        "images or tags",
    )
    p.add_argument("--version", action="version", version=f"notekit {_version()}")
    sub = p.add_subparsers(dest="command", required=True)

    dupp = sub.add_parser(
        "duplicates", help="find notes that are copies of each other"
    )
    dupp.add_argument("--json", action="store_true")
    dupp.set_defaults(func=cmd_duplicates)

    dr = sub.add_parser("doctor", help="check permissions and access")
    dr.add_argument("--native", action="store_true",
                    help="also run the native helper's preflight and report its "
                         "manifest, this macOS build and the replica IDs")
    dr.set_defaults(func=cmd_doctor)
    sub.add_parser("tree", help="folder tree with note counts").set_defaults(
        func=cmd_tree
    )

    ls = sub.add_parser("ls", help="list notes")
    ls.add_argument("--folder", help="filter by folder path substring")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_ls)

    find = sub.add_parser("find", help="search titles and snippets")
    find.add_argument("query")
    find.set_defaults(func=cmd_find)

    show = sub.add_parser(
        "show", help="metadata for one note, with the UUID a note-link to it takes")
    show.add_argument("note", help="id, pNNN, or title")
    show.set_defaults(func=cmd_show)

    insp = sub.add_parser("inspect", help="full fidelity report for one note")
    insp.add_argument("note")
    insp.set_defaults(func=cmd_inspect)

    read = sub.add_parser("read", help="decompose a note into a working set")
    read.add_argument("note")
    read.add_argument("--out", required=True, help="directory to create")
    read.add_argument("--force", action="store_true")
    read.add_argument("--format", choices=["html", "native"], default="native",
                      help="native, the default, writes note.txt, the note's text with "
                           "links and attachment tokens; html writes body.html and the "
                           "images as files, for --path headless and --path paste")
    read.set_defaults(func=cmd_read)

    edit = sub.add_parser("edit", help="write a working set back to a note")
    edit.add_argument("note")
    edit.add_argument("--from", dest="from_dir", required=True,
                      help="working set directory produced by `notekit read`")
    edit.add_argument("--apply", action="store_true",
                      help="actually write; without this it is a dry run")
    edit.add_argument("--allow-link-loss", action="store_true",
                      help="write even when links could not be located")
    edit.add_argument("--allow-size-loss", action="store_true",
                      help="paste without putting View As sizes back: images and "
                           "link previews come back at the note's setting")
    edit.add_argument("--path", choices=["headless", "paste", "native"],
                      default="native",
                      help="native, the default, takes a note.txt working set and "
                           "edits only what changed, through Notes' own model "
                           "layer; headless and paste take one from read --format "
                           "html and rewrite the body: headless through "
                           "AppleScript, paste by driving the UI, which carries "
                           "images, tables and link previews")
    edit.add_argument("--finish", choices=["native", "ui"], default=None,
                      help="how notekit puts back what the body write cannot "
                           "carry, today a tagged note's tags: native, the "
                           "default, through Notes' own model layer with "
                           "Notes.app left open; or ui, typed "
                           f"through the UI, switched off unless {tags.SWITCH}=1")
    edit.add_argument("--tags", choices=["native", "typed"], default=None,
                      help="the older spelling of --finish: typed is ui")
    edit.set_defaults(func=cmd_edit)

    mv = sub.add_parser("move", help="move a note to another folder")
    mv.add_argument("note")
    mv.add_argument("--to", required=True, help="target folder name or path")
    mv.add_argument("--apply", action="store_true")
    mv.set_defaults(func=cmd_move)

    tr = sub.add_parser("trash", help="move a note to Recently Deleted")
    tr.add_argument("note")
    tr.add_argument("--apply", action="store_true")
    tr.set_defaults(func=cmd_trash)

    cr = sub.add_parser("create", help="create a note from note.txt or an HTML file")
    cr.add_argument("--folder", required=True)
    cr.add_argument(
        "--from", dest="from_file", required=True,
        help="note.txt, an HTML file when --path headless, or an HTML working "
             "set directory when --path paste",
    )
    cr.add_argument("--apply", action="store_true")
    cr.add_argument(
        "--path", choices=["headless", "paste", "native"], default="native",
        help="native, the default, takes note.txt (text, links and checklist "
             "items) and makes the note through Notes' own factory, with "
             "Notes.app left open; add images afterwards with append --image. "
             "headless takes an HTML file. paste takes an HTML working set, "
             "images included, and drives the UI",
    )
    cr.add_argument("--allow-size-loss", action="store_true",
                    help="with --path paste, create even though the source's "
                         "View As sizes will come back Large")
    cr.set_defaults(func=cmd_create)

    ap = sub.add_parser("append", help="add content to the end of a note")
    ap.add_argument("note")
    ap.add_argument("--from", dest="from_file",
                    help="an HTML file with the text to add; optional with --image")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-link-loss", action="store_true")
    ap.add_argument("--path", choices=["headless", "native"], default="native",
                    help="native, the default, adds text and links through Notes' own model layer, "
                    "without rewriting the note, so it works on notes with images, "
                    "note-links and tags")
    ap.add_argument("--image", action="append", metavar="FILE",
                    help="on the native path, add an image file on a line of its own "
                         "after the text; repeat for more")
    ap.set_defaults(func=cmd_append)

    rn = sub.add_parser("rename", help="change a note's title")
    rn.add_argument("note")
    rn.add_argument("--title", required=True)
    rn.add_argument("--apply", action="store_true")
    rn.add_argument("--allow-link-loss", action="store_true")
    rn.add_argument("--path", choices=["headless", "native"], default="native",
                    help="native, the default, edits only the first line, through Notes' own model "
                         "layer, on any note but a locked or shared one")
    rn.set_defaults(func=cmd_rename)

    cp = sub.add_parser("copy", help="duplicate a note into a folder")
    cp.add_argument("note")
    cp.add_argument("--to", required=True)
    cp.add_argument("--title")
    cp.add_argument("--apply", action="store_true")
    cp.add_argument("--allow-link-loss", action="store_true")
    cp.set_defaults(func=cmd_copy)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ids.AmbiguousNote, ids.NoteNotFound) as exc:
        return _die(str(exc))
    except NotesStoreUnavailable as exc:
        return _die(str(exc))
    except (ops.FolderNotFound, ops.AmbiguousFolder) as exc:
        return _die(str(exc))
    except snapshot.SnapshotError as exc:
        return _die(str(exc))
    except osa.AppleScriptError as exc:
        return _die(f"AppleScript: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
