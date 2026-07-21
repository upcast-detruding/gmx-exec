"""Write-ahead journal + single-writer lock. The record is written and fsynced
BEFORE the action it authorizes — that ordering is the whole design, and crash recovery
rests on it. Append-only JSONL in the operator's state directory (gitignored, never in a repo).

Record grammar (order sends):
    INTENT_BUILT → GATE_PASS → SIGNED → BROADCAST → CONFIRMED | ABANDONED
Admin sends replace the first two with ADMIN_BUILT → ADMIN_PASS. Every record carries a
`kind` and the fields its stage needs; the reconciler reads them back by name.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from ..errors import JournalError


class Journal:
    def __init__(self, state_dir) -> None:
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "journal.jsonl"
        self.lock_path = self.dir / "journal.lock"
        self._lock_fd: int | None = None

    def acquire(self) -> None:
        """O_CREAT|O_EXCL lock (Windows-friendly). A second instance refuses to start."""
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise JournalError(f"another instance holds the lock: {self.lock_path}") from None
        os.write(fd, f"{os.getpid()} {int(time.time())}".encode())
        os.fsync(fd)
        self._lock_fd = fd

    def release(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None
            try:
                os.unlink(self.lock_path)
            except FileNotFoundError:
                pass

    def append(self, kind: str, **fields) -> dict:
        """Append one fsynced record. Refuses without the lock — no unsequenced writes."""
        if self._lock_fd is None:
            raise JournalError("append without the single-writer lock")
        record = {"kind": kind, **fields}
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return record

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def __enter__(self) -> "Journal":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
