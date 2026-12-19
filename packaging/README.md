# Packaging

- `homebrew/notekit.rb` is a copy of the formula in the tap
  [FWDavide/homebrew-notekit](https://github.com/FWDavide/homebrew-notekit),
  which is the one `brew install FWDavide/notekit/notekit` uses. It builds
  both Swift helpers from source and installs the Python package into a
  private virtualenv, where notekit finds the helpers (`notekit/helpers.py`).
  For a new release, update `url` and `sha256` in both.
- `../.claude-plugin/` makes the repository a Claude Code plugin marketplace
  holding one plugin, the skill in `skill/`. A user's install stays on the
  plugin's `version` until it changes, so it moves with each release.

## A release

1. Set the version in `pyproject.toml` (then `uv lock`), in
   `notekit/mcp_server.py`, in the README's status line and in
   `.claude-plugin/plugin.json`. Push, and wait for CI.
2. Tag `vX.Y.Z` on that commit, push the tag, and create the GitHub release.
3. Set the formula's `url` to the tag's archive and `sha256` to its hash
   (`curl -fsSL <url> | shasum -a 256`), in the tap and here. Check it with
   `brew install` and `brew audit --strict FWDavide/notekit/notekit`.

## Signing and notarisation

There are no binary releases. The helpers are built on the user's own Mac,
by Homebrew or by `swift build`, and a binary built locally needs no
notarisation to run. They are signed ad hoc by the linker, which is enough.

If a prebuilt release is ever offered, both helpers would need signing with
a Developer ID, the hardened runtime, and notarising. `notekit-native` loads
Apple's private NotesShared and NotesUI frameworks at run time, so check that
the hardened runtime does not stop it before shipping one.
