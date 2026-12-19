**What this changes, and why**

**Can it lose anything without saying so?** How is that ruled out?

**Tests**

- [ ] `uv run pytest` and `uv run ruff check notekit tests` pass
- [ ] `swift build -c release` passes in `bridge/`
- [ ] Store-copy tests (`NOTEKIT_COPY_TESTS=1`), if the native helper changed
- [ ] Live tests run (name them, and the macOS build):

**A new measurement?** If this rests on something new Notes does, say how it
was measured, and point to the comment and the test that record it.
