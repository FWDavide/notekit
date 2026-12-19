---
name: New macOS build
about: notekit refuses native writes on a macOS build it has not been checked against
labels: macos-build
---

**macOS build** (`sw_vers -buildVersion`):

**`notekit doctor --native`** (see CONTRIBUTING.md, "A new macOS build"):

```
(paste its output)
```

**Did the store-copy tests pass?** (`NOTEKIT_COPY_TESTS=1 uv run pytest tests/test_native_copy.py`)
