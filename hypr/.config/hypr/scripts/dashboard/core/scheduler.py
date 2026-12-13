from __future__ import annotations

import hashlib
import math
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .models import ID_PATTERN, MAX_TIMESTAMP, DashboardState, Event

LAUNCHER = str(Path.home() / ".local/bin/productivity-dashboard")


def _slug(event_id: str) -> str:
    """A systemd-safe identifier that never echoes unreviewed input."""
    if ID_PATTERN.fullmatch(event_id or ""):
        return event_id[:12]
    return hashlib.sha256((event_id or "").encode("utf-8")).hexdigest()[:12]


def _unit(event_id: str) -> str:
    return f"productivity-dashboard-{_slug(event_id)}"


def cancel(event_id: str) -> None:
    if not shutil.which("systemctl"):
        return
    subprocess.run(
        ["systemctl", "--user", "stop", f"{_unit(event_id)}.timer"],
        check=False,
        capture_output=True,
        timeout=5,
    )


def arm(event: Event) -> None:
    """Schedule a one-shot systemd timer at the exact notification second."""
    cancel(event.id)
    if not event.notify_at or event.notified or event.dismissed:
        return
    if not shutil.which("systemd-run") or not shutil.which("systemctl"):
        return
    if not 0 < event.notify_at <= MAX_TIMESTAMP:
        return
    # systemd calendar timers fire on whole seconds; round up so the event is
    # never considered "not yet due" when the timer fires.
    try:
        when = datetime.fromtimestamp(math.ceil(event.notify_at)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except (OverflowError, OSError, ValueError):
        return
    subprocess.run(
        [
            "systemd-run",
            "--user",
            "--unit",
            _unit(event.id),
            "--on-calendar",
            when,
            # systemd's default AccuracySec is 1 minute, which makes an
            # exact-time notification arrive visibly late.
            "--timer-property=AccuracySec=100ms",
            "--collect",
            LAUNCHER,
            "--check-notifications",
        ],
        check=False,
        capture_output=True,
        timeout=10,
    )


def arm_all(state: DashboardState) -> None:
    for event in state.events:
        if not event.notified and not event.dismissed and event.notify_at:
            arm(event)
