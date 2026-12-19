# Contributing

Thanks for looking. notekit exists to edit Apple Notes without silently
destroying them, so every change is judged on one question first: can it lose
something without saying so?

## Before you start

- Read [How a write stays safe](README.md#how-a-write-stays-safe). Every rule
  in the code comes from something measured, usually by breaking a note, and
  the comment beside it says what it guards against.
- For anything bigger than a small fix, open an issue first so we can agree on
  the approach.

## Setting up

notekit uses [uv](https://docs.astral.sh/uv/). `uv sync` makes `.venv` with
notekit, the MCP extra, pytest and ruff:

```
git clone <this repo> && cd notekit
uv sync --all-extras
(cd bridge && swift build -c release)
uv run pytest
uv run ruff check notekit tests
```

The unit tests need no Notes access. The store-copy tests run the native helper
against a copy of your own database and never write to the live one:

```
NOTEKIT_COPY_TESTS=1 uv run pytest tests/test_native_copy.py
```

## Live tests

`tests/live_*.py` write to your real Notes, in a folder called
`⚙︎ Notekit Sandbox`, and trash what they create. They cannot run in CI. Run
them on a Mac you are happy to test on, with nothing typed into Notes while
they run, and say in your pull request which ones you ran and on which macOS
build. Each file's header says what it touches.

## Rules for changes

- **Refuse rather than damage.** If a write cannot prove it keeps something,
  it refuses and says why.
- **Measure, then build.** A rule that rests on a new behaviour of Notes says
  in its comment what was measured, and a test pins it.
- **Never write the SQLite database or blob bytes directly.**
- **Never print note text** in logs or tests: identifiers and counts only.
- **Native code** stays behind the manifest: a new private selector needs an
  entry with its type encoding in `NKSession.m`.
- Keep commits small and focused, and describe what changed and why.

## A new macOS build

Native writes run on every macOS 27 release. Two builds, 26A434 and 26B131,
were measured; on any other, the helper's manifest check guards each write and
refuses if Apple has changed a private method notekit calls. Another macOS
version refuses until it has been validated.

After a macOS update, check yours:

1. Run `notekit doctor --native`. Its manifest line compares every private
   method notekit calls with what it expects, and must say "all as expected".
2. Run the store-copy tests above. They write through the helper into a copy
   of your database, never the live one.
3. Open an issue with the "New macOS build" template, with both outputs.

A macOS 27 build that passes both is added to `VALIDATED_BUILDS` in
`notekit/write_native.py`. For a new macOS version, the number its builds
start with is also added to `SUPPORTED_MAJORS`, which is what lets native
writes run on it.
