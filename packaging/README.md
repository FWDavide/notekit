# Packaging

- `homebrew/notekit.rb` is the formula for a tap. It builds both Swift
  helpers from source and installs the Python package into a private
  virtualenv, where notekit finds the helpers (`notekit/helpers.py`).

## Signing and notarisation

There are no binary releases. The helpers are built on the user's own Mac,
by Homebrew or by `swift build`, and a binary built locally needs no
notarisation to run. They are signed ad hoc by the linker, which is enough.

If a prebuilt release is ever offered, both helpers would need signing with
a Developer ID, the hardened runtime, and notarising. `notekit-native` loads
Apple's private NotesShared and NotesUI frameworks at run time, so check that
the hardened runtime does not stop it before shipping one.
