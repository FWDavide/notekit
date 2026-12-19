"""notekit's own CRDT replica ID, and the guards that keep it safe to reuse.

Every character a replica writes gets an ID made of the replica and a clock, and
no ID may ever be issued twice. A process outside Notes gets a new random replica
on every run, which adds an entry to the note's replica table on every edit
forever. notekit keeps one persisted ID instead, guarding the one way
that goes wrong: the local store falling behind what that ID has already issued,
after which the next edit would issue those IDs again.

  * **One ID per Mac and account,** made on first use and kept in
    `~/Library/Application Support/notekit/replicas.json`, which is not synced,
    with the hardware UUID and account it was made for.
  * **One native write at a time,** under an exclusive lock held from the check
    until the write is verified or rolled back.
  * **A high-water mark per note:** the text clock notekit's ID held after each
    verified write. A note whose table is behind that mark, or has lost the ID,
    has been restored to before notekit's write.
  * **Rotate, do not refuse.** A stale note, or a binding made on another Mac,
    retires the ID and mints a new one. That costs one table entry. A retired ID
    is never used again.
  * **Never borrow** an Apple bundle's replica ID.

What this cannot catch is a restore that rolls back the store and this file
together while iCloud already holds later edits from the same ID. Notes' own
replicas share that exposure.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import protobuf

ROOT = Path.home() / "Library" / "Application Support" / "notekit"
LOCK_TIMEOUT = 60.0


class ReplicaBusy(RuntimeError):
    """Another native write holds the lock."""


def hardware_uuid() -> str:
    out = subprocess.run(
        ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
        capture_output=True, text=True, timeout=10,
    ).stdout
    for line in out.splitlines():
        if "IOPlatformUUID" in line:
            return line.split("=")[-1].strip().strip('"').upper()
    raise RuntimeError("no hardware UUID from ioreg")


@dataclass
class Binding:
    """One Mac and account's replica, and what it has issued per note."""

    hardware: str
    account: str
    replica: str
    retired: list[str] = field(default_factory=list)
    #: note UUID -> the text clock notekit's replica held after its last
    #: verified write there.
    marks: dict[str, int] = field(default_factory=dict)


class Replicas:
    def __init__(self, root: Path = ROOT, hardware: str | None = None):
        self.root = root
        self.path = root / "replicas.json"
        self.lock_path = root / "replicas.lock"
        self._hardware = hardware
        self._lock = None

    @property
    def hardware(self) -> str:
        if self._hardware is None:
            self._hardware = hardware_uuid()
        return self._hardware

    # ---- storage ------------------------------------------------------

    def _load(self) -> list[Binding]:
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return [Binding(**b) for b in data.get("bindings", [])]

    def _save(self, bindings: list[Binding]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"bindings": [b.__dict__ for b in bindings]}, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    # ---- the lock -----------------------------------------------------

    @contextlib.contextmanager
    def locked(self, timeout: float = LOCK_TIMEOUT):
        """Hold the one-writer lock. Two writers on one ID would issue one clock."""
        self.root.mkdir(parents=True, exist_ok=True)
        fh = self.lock_path.open("a+")
        deadline = time.time() + timeout
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    fh.close()
                    raise ReplicaBusy(
                        f"another native write has held {self.lock_path} for "
                        f"{timeout:.0f}s"
                    )
                time.sleep(0.25)
        self._lock = fh
        try:
            yield self
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            fh.close()
            self._lock = None

    def _require_lock(self) -> None:
        if self._lock is None:
            raise RuntimeError("replica state is read and changed only under the lock")

    # ---- the ID -------------------------------------------------------

    def for_note(self, account: str, note: str, blob: bytes | None) -> tuple[str, str | None]:
        """The ID to write a note as, and why it was rotated, if it was.

        Rotates when this Mac's binding is missing its hardware match, when the
        note has lost notekit's ID although a write was recorded there, or when
        the note's clock for it is behind the recorded mark.
        """
        self._require_lock()
        bindings = self._load()
        mine = next(
            (b for b in bindings if b.account == account and b.hardware == self.hardware),
            None,
        )
        reason = None
        if mine is None:
            mine = Binding(self.hardware, account, _mint(bindings))
            bindings.append(mine)
        elif blob is not None and note in mine.marks:
            clock = protobuf.replica_clock(blob, mine.replica)
            if clock is None or clock < mine.marks[note]:
                reason = (
                    f"the note's clock for {mine.replica} is "
                    f"{'gone' if clock is None else clock}, behind the "
                    f"{mine.marks[note]} notekit recorded, so the store was "
                    f"restored to before notekit's last write there"
                )
                self._rotate(mine, bindings)
        self._save(bindings)
        return mine.replica, reason

    def record(self, account: str, note: str, blob: bytes) -> None:
        """After a verified write: the note's clock for notekit's ID is the mark."""
        self._require_lock()
        bindings = self._load()
        mine = next(
            b for b in bindings if b.account == account and b.hardware == self.hardware
        )
        clock = protobuf.replica_clock(blob, mine.replica)
        if clock is not None:
            mine.marks[note] = max(clock, mine.marks.get(note, 0))
        self._save(bindings)

    def _rotate(self, mine: Binding, bindings: list[Binding]) -> None:
        mine.retired.append(mine.replica)
        mine.replica = _mint(bindings)
        mine.marks = {}


def _mint(bindings: list[Binding]) -> str:
    """A new random ID, never one this file has ever used or retired."""
    used = {b.replica for b in bindings} | {r for b in bindings for r in b.retired}
    while True:
        candidate = str(uuid.uuid4()).upper()
        if candidate not in used:
            return candidate
