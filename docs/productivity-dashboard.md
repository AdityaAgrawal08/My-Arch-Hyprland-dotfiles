# Productivity Dashboard

**Status:** Implemented for the reference deployment (Hyprland 0.56, Waybar 0.15, PySide6 6.12).

## Purpose

A three-section desktop dashboard (Todo, Calendar, Events) opened by clicking
the Waybar date/time module. It is a normal always-on-top Qt window, not a
layer-shell overlay or a terminal UI.

## Files

| Path | Role |
| --- | --- |
| `hypr/.config/hypr/scripts/dashboard/` | Application package (core + UI). |
| `hypr/.config/hypr/scripts/dashboard/systemd/` | User timer units. |
| `local/.local/bin/productivity-dashboard` | Toggle launcher / timer entry point. |
| `waybar/.config/waybar/config.jsonc` | Clock `on-click` hook. |
| `hypr/.config/hypr/hyprland.lua` | Floating window rule for the dashboard (matched by window title). |
| `tests/dashboard/` | Headless core, UI, launcher, integration, and security tests. |

## Architecture

```
dashboard/
├── main.py          # GUI and --check-notifications entry points
├── app.py           # QApplication, periodic event check, SIGTERM handling
├── core/
│   ├── models.py    # Todo, Subtask, Event, CalendarSelection, DashboardState
│   ├── store.py     # locked, atomic JSON persistence
│   ├── calendar_logic.py
│   ├── events.py    # deadline completion + notification dedupe
│   ├── notifier.py
│   └── hypr_integration.py
└── ui/
    ├── theme.py     # centralized colors/QSS/animation helpers
    ├── widgets.py   # cards, headers, buttons, custom dialogs
    ├── window.py    # frameless shell + panel layout
    └── <section>.py # todo, calendar, events
```

## State

Todo rows show only the task name; clicking a name opens the edit form. A task
can hold subtasks that can be added, edited, deleted and struck through inside
that form. When every subtask is struck, the parent task is struck automatically
and the active count drops. Events can be edited or deleted from the event row.

All data lives in `~/.local/share/productivity-dashboard/state.json`.
Writes are atomic (temp file + `os.replace`) and guarded by an advisory
`flock`. A missing or corrupt file falls back to an empty state.

## Hardening

- State is validated on load. IDs must be uuid4 hex strings (invalid ones are
  regenerated), and timestamps must be finite and inside 1970..2100; `NaN`,
  `inf`, negative and absurd values become `0` so they can never reach
  `datetime`/`math.ceil`/`systemd-run`. The state reader refuses symlinks
  (`O_NOFOLLOW`) and files larger than 8 MiB.
- The state directory is `0700`; the state, lock, and notify-lock files are
  `0600`. The launcher keeps its PID/close/click files in a private
  `$XDG_RUNTIME_DIR/productivity-dashboard/` directory (`0700`), rejects
  symlinked runtime paths, and uses one `close.<pid>` file per instance.
- Task/event names and descriptions are rendered with `Qt.PlainText`; the
  `notify-send` fallback escapes Pango markup (`&`, `<`, `>`). A crafted name
  cannot inject HTML/rich text into the UI or the notification daemon.
- Event IDs are validated at the state and CLI boundaries, the popup is spawned
  with one `--notify=<id>` token, and systemd unit names are built from a
  validated ID (or a SHA-256 fallback), never from raw state.
- Notification dispatch is serialized with a non-blocking `flock`, and a run
  shows at most one popup (`MAX_POPUPS_PER_RUN`). A timer that fires while a
  popup is open skips; the event stays due for the next minutely check. The
  oneshot therefore never approaches its 180 s timeout, and no event is shown
  twice.
- Hyprland window addresses are checked against `^0x[0-9a-fA-F]{1,16}$` before
  being interpolated into `hyprctl eval` Lua.

## Usage

- Click the Waybar clock/date to open the dashboard; click it again to close.
- `Escape` or a click outside the card also closes it.
- Event notifications fire at the **exact configured second** via a transient
  systemd timer (`systemd-run --user --on-calendar=...`) armed whenever an
  event is saved or snoozed. A persistent minutely timer remains as a reboot /
  catch-up fallback.
- The notification is a real always-on-top popup with two **clickable buttons**:
  **Snooze · 5 min** (default — ignoring or closing the popup also snoozes it)
  and **Dismiss** (no further reminder). The title is
  `{Name} - {Event time (dd-MM-yyyy HH:mm)}`.
- A snooze that would land at or past the event time is dropped from the
  schedule entirely.

## Verification

```bash
python3 -m compileall -q ~/.config/hypr/scripts/dashboard
bash -n ~/.local/bin/productivity-dashboard
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests/dashboard -t .
~/.local/bin/productivity-dashboard --check-notifications
systemctl --user status productivity-dashboard-notify.timer
```
