from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .models import DashboardState

DATA_HOME = Path(os.path.expanduser(os.environ.get("XDG_DATA_HOME", "~/.local/share")))
STATE_DIR = DATA_HOME / "productivity-dashboard"
STATE_FILE = STATE_DIR / "state.json"
LOCK_FILE = STATE_DIR / "state.lock"
NOTIFY_LOCK_FILE = STATE_DIR / "notify.lock"
# A legitimate dashboard state is a few KB. Refuse to load an unbounded or
# linked file so corrupt/hostile state can never exhaust memory.
MAX_STATE_BYTES = 8 * 1024 * 1024


def _ensure_dir() -> None:
    """Create the state directory private to this user (0700)."""
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        STATE_DIR.chmod(0o700)
    except OSError:
        pass


@contextmanager
def locked() -> Iterator[None]:
    """Serialize all readers and writers with an advisory file lock."""
    _ensure_dir()
    fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def notify_lock() -> Iterator[bool]:
    """Try to become the single notification dispatcher.

    Yields True when the lock was acquired and False when another process is
    already showing a popup. Held for the whole check so two timers can never
    display the same event twice.
    """
    _ensure_dir()
    fd = os.open(NOTIFY_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def load() -> DashboardState:
    with locked():
        try:
            # O_NOFOLLOW plus a hard size cap: a symlinked or oversized state
            # file is treated as corrupt instead of being followed/read.
            fd = os.open(STATE_FILE, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(MAX_STATE_BYTES + 1)
            if len(raw) > MAX_STATE_BYTES:
                raise ValueError("state file is too large")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("state root is not an object")
            return DashboardState.from_dict(data)
        except (
            OSError,
            ValueError,
            TypeError,
            RecursionError,
            MemoryError,
            json.JSONDecodeError,
        ):
            return DashboardState()


def save(state: DashboardState) -> bool:
    """Atomically write the state. Returns True on success."""
    with locked():
        fd, tmp_name = tempfile.mkstemp(dir=STATE_DIR, prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state.to_dict(), handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, STATE_FILE)
            return True
        except (OSError, TypeError, ValueError):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            return False


def reset() -> bool:
    with locked():
        try:
            STATE_FILE.unlink(missing_ok=True)
            return True
        except OSError:
            return False
