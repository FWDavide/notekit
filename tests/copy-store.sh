#!/bin/sh
# Make a consistent copy of the live Notes store for the store-copy tests to open.
# `.backup` reads through SQLite, so the copy includes what is still in the WAL,
# and the live store is only ever opened read-only.
set -eu
dest=${1:?usage: copy-store.sh DIR}
live="$HOME/Library/Group Containers/group.com.apple.notes"
case $dest in /*) abs=$dest ;; *) abs=$PWD/$dest ;; esac
case $abs in
  "$live"*) echo "refusing: DIR is inside the live Notes container" >&2; exit 2 ;;
esac
mkdir -p "$dest"
sqlite3 "file:$live/NoteStore.sqlite?mode=ro" ".backup \"$dest/NoteStore.sqlite\""
echo "$dest/NoteStore.sqlite"
