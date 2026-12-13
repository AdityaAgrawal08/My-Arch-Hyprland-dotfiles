from __future__ import annotations

import os
import stat
from pathlib import Path

# All runtime files live in a private (0700) subdirectory. The launcher uses
# the same layout, so keep the names in sync with
# local/.local/bin/productivity-dashboard.
RUNTIME_ROOT = (
    Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    / "productivity-dashboard"
)
PID_FILE = RUNTIME_ROOT / "dashboard.pid"
CLOSE_PREFIX = "close."


def _runtime_dir() -> Path | None:
    """Create (or validate) the private runtime directory."""
    try:
        RUNTIME_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = RUNTIME_ROOT.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return None
    try:
        RUNTIME_ROOT.chmod(0o700)
    except OSError:
        pass
    return RUNTIME_ROOT


def read_pid() -> int | None:
    """PID of the running dashboard instance, or None when absent/invalid."""
    root = _runtime_dir()
    if root is None:
        return None
    path = root / PID_FILE.name
    try:
        if path.is_symlink():
            return None
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() and int(text) > 0 else None


def _close_path(root: Path, pid: int) -> Path:
    return root / f"{CLOSE_PREFIX}{pid}"


def request_close(pid: int | None = None) -> None:
    """Ask one instance to close. Defaults to the PID recorded by the launcher."""
    root = _runtime_dir()
    if root is None:
        return
    target = read_pid() if pid is None else pid
    if target is None or target <= 0:
        return
    path = _close_path(root, target)
    try:
        if path.is_symlink():
            return
        path.touch()
    except OSError:
        pass


def close_requested(pid: int | None = None) -> bool:
    """Whether this process (or `pid`) has been asked to close."""
    target = os.getpid() if pid is None else pid
    path = RUNTIME_ROOT / f"{CLOSE_PREFIX}{target}"
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def clear_close_request(pid: int | None = None) -> None:
    target = os.getpid() if pid is None else pid
    try:
        (RUNTIME_ROOT / f"{CLOSE_PREFIX}{target}").unlink(missing_ok=True)
    except OSError:
        pass
