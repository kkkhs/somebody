"""Single-instance advisory file lock (flock) to prevent duplicate bot daemons."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from typing import TextIO


class LockAlreadyHeldError(RuntimeError):
    """Raised when another somebody instance already holds the flock."""


class SingleInstanceLock:
    """Exclusive non-blocking flock wrapper with PID recording."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fp: TextIO | None = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = self.lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            fp.close()
            raise LockAlreadyHeldError(
                f"Another somebody instance already holds lock: {self.lock_path}"
            ) from exc
        fp.seek(0)
        fp.truncate()
        fp.write(f"{os.getpid()}\n")
        fp.flush()
        self._fp = fp

    def release(self) -> None:
        if self._fp is None:
            return
        try:
            fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
        finally:
            self._fp.close()
            self._fp = None

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
