# Hyprland Automation Scripts

**Status:** Verified for syntax and selected runtime paths; individual scripts
are noted below.

## Purpose

Describes the helper scripts in `hypr/.config/hypr/scripts/` that provide
battery notifications, UI scaling, cursor zoom, Waybar scaling, workspace
management, power control, close confirmation, and night-light control.

## Scope

In scope:

- `battery-notify.sh`, `battery-notify.c`, compiled `battery-notify`
- `ui-scale.py`
- `zoom_toggle.sh`
- `waybar-scale.py`
- `switch_workspace.sh`
- `circular_workspace.sh`
- `increase_workspace.sh`
- `delete_and_shift_workspaces.sh`
- `power-menu.sh`
- `confirm_close.sh`
- `night_light_toggle.sh`
- `compile_flags.txt` and `__pycache__/`

Out of scope:

- Wallpaper/autotheme scripts (see
  [autotheme-and-wallpaper-engine.md](autotheme-and-wallpaper-engine.md)).
- Hyprland compositor configuration (see
  [hyprland-configuration.md](hyprland-configuration.md)).

## Script inventory

| File | Runtime | Purpose |
| --- | --- | --- |
| `battery-notify.sh` | Bash | Compile and run the C notifier |
| `battery-notify.c` | C | UPower D-Bus threshold notifications |
| `battery-notify` | Binary | Tracked but Stow-ignored; rebuilt on demand |
| `ui-scale.py` | Python | Change focused monitor scale |
| `zoom_toggle.sh` | Bash | Toggle, animate and live-adjust built-in cursor zoom |
| `waybar-scale.py` | Python | Scale and theme Waybar CSS |
| `switch_workspace.sh` | Bash | Previous/next populated workspace |
| `circular_workspace.sh` | Bash | Cycle populated workspaces |
| `increase_workspace.sh` | Bash | Focus max workspace ID + 1 |
| `delete_and_shift_workspaces.sh` | Bash | Compact workspace IDs |
| `power-menu.sh` | Bash | Wofi power menu |
| `confirm_close.sh` | Bash | Confirmation for busy terminals |
| `night_light_toggle.sh` | Bash | Toggle `hyprsunset -t 3000` |
| `compile_flags.txt` | Text | clangd flags for the C notifier |
| `__pycache__/` | Runtime | Python bytecode cache |

## Battery notifier

### `battery-notify.sh`

```bash
SCRIPT_DIR="$HOME/.config/hypr/scripts"
SRC="$SCRIPT_DIR/battery-notify.c"
BIN="$SCRIPT_DIR/battery-notify"

if [[ ! -f "$BIN" ]] || [[ "$SRC" -nt "$BIN" ]]; then
    gcc -O2 "$SRC" -o "$BIN" $(pkg-config --cflags --libs gio-2.0)
fi
exec "$BIN"
```

The script compiles the C source when the binary is missing or older than the
source, then replaces itself with the binary. The binary is tracked in the
repository but is excluded from Stow by `install.sh`
(`--ignore='battery-notify$'`).

Dependencies: `gcc`, `pkg-config`, GLib/GIO, UPower, a notification daemon.

### `battery-notify.c`

Behavior:

- Acquires a single-instance write lock at
  `$XDG_RUNTIME_DIR/battery-notify.lock`, falling back to `/tmp`.
- Connects to the session and system D-Bus.
- Finds a UPower device whose object path contains `battery_`.
- Reads initial `OnBattery` and `Percentage`.
- Subscribes to UPower `PropertiesChanged`.
- Low-battery thresholds: **25%, 15%, 10%, 5%**.
  - Each threshold fires once per discharge.
  - It re-arms when the percentage rises above the threshold.
  - If several thresholds are crossed at once, lower thresholds are marked as
    notified without separate notifications.
- High threshold: **95%** while charging.
  - Fires once per charging session.
  - Starting plugged in at or above 95% marks it as already notified.
- Sends notifications with app name `Battery Monitor`, urgency byte `1`, and a
  20-second timeout.
- Writes timestamped status lines to stdout.

Limitations:

- No systemd unit; started by Hyprland autostart.
- Exits with an error if UPower or a battery device is unavailable.
- The tracked binary can be stale; the wrapper rebuilds it when the source is
  newer.

## UI scaling

`ui-scale.py` changes the focused monitor’s Hyprland scale.

Usage:

```bash
ui-scale.py up
ui-scale.py down
```

Behavior:

- Candidate scales:
  `1.0, 1.1, 1.2, 1.25, 1.3, 1.4, 1.5, 1.6, 1.7, 1.75, 1.8, 1.875, 2.0,
  2.25, 2.4, 2.5`.
- Filters candidates that produce whole-pixel logical dimensions.
- Selects the next valid scale.
- Applies it with `hyprctl eval`:
  ```lua
  hl.monitor({ output = "<name>", mode = "<W>x<H>@<R>",
               position = "<X>x<Y>", scale = <scale> })
  ```
- Verifies the change by polling `hyprctl -j monitors` for up to 10 × 50 ms.
- Calls `waybar-scale.py apply`.
- Sends a notification with the new scale and logical resolution.

Limitations:

- Runtime-only; a config reload or login restores `1.5`.
- Only the focused monitor is changed.
- Some monitor modes have no valid whole-pixel scale candidates.

## Cursor zoom

`zoom_toggle.sh` toggles Hyprland’s built-in cursor magnifier around the
pointer and handles the no-UI `SUPER+Shift+Z` adjustment submap.

Saved max state:

- `${XDG_STATE_HOME:-~/.local/state}/hypr/zoom-factor`, normally
  `~/.local/state/hypr/zoom-factor`.
- Plain decimal text (for example `2.50`), written atomically with mode `0600`
  inside a `0700` directory.
- Outside the dotfiles repository, so it survives reloads and is never
  committed.
- Missing, corrupt, oversized, non-regular or symlinked files fall back to the
  default `2.0`; values are clamped to `1.0–5.0`.

In-progress adjustment state:

- `$XDG_RUNTIME_DIR/hypr-zoom-adjust/session` stores the pre-adjustment zoom
  factor and current preview factor (`0600` in a `0700` runtime directory).
- A `flock` lock in the same directory serializes repeated key steps.
- The session file is removed on `Enter` or `Esc`; a config reload resets the
  live zoom and starts fresh on the next invocation.

Usage:

```bash
zoom_toggle.sh                    # toggle 1.0 <-> saved max (animated)
zoom_toggle.sh 3.0                # toggle 1.0 <-> 3.0 (one-off, not saved)
zoom_toggle.sh --get              # print saved max (default 2.0)
zoom_toggle.sh --adjust-start     # start preview session (internal bind)
zoom_toggle.sh --adjust-step 1    # step preview up 0.25 (also -1 for down)
zoom_toggle.sh --adjust-commit    # save preview and keep it applied
zoom_toggle.sh --adjust-cancel    # restore pre-session zoom
```

Toggle behavior (`SUPER+Z`):

- Rejects a non-numeric factor outside `1.0–10.0` with exit code 2.
- Runs a single `hyprctl eval` that reads
  `hl.get_config("cursor.zoom_factor")` and applies a `~240 ms` ease-out cubic
  tween using Hyprland’s Lua `hl.timer` (15 steps × 16 ms). Overlapping
  animations cancel the previous timer through `_G.__zoom_anim`.
- Treats the current value as zoomed when it is above `1.0`; if zoomed, the
  default toggle animates to `1.0`, otherwise to the saved max.

Adjustment mode (submap `zoom-adjust`, bound to `SUPER+Shift+Z`):

- No window, overlay, screenshot, or GUI process is created. Only Hyprland’s
  native cursor magnifier changes live on the current workspace.
- On entry, reads the live zoom factor. If zoom is off (`1.0`), the preview
  starts at `1.0`; if zoom is active, it starts at the live factor. The
  preview is applied immediately.
- `Up` increases and `Down` decreases the live factor by `0.25×` per press
  (repeating while held), clamped to `1.0–5.0×`. Changes are applied directly
  with `hl.config`, canceling any in-flight tween. With
  `cursor:zoom_disable_aa = true` (set in `hyprland.lua`), the settled preview
  uses nearest-neighbor sampling, so it is pixel-crisp rather than blurred;
  fractional factors show harder, jagged pixel edges.
- `Enter` saves the preview atomically as the new default and leaves the live
  zoom applied at that level. `Esc` leaves the saved default untouched and
  animates the live zoom back to the factor active before entering. Both exit
  the submap.
- While the submap is active, `Up`/`Down`/`Enter`/`Esc` are captured by
  Hyprland; mouse input still works.
- The script uses only Hyprland Lua plus `bash`, `awk`, and `flock`; it needs
  no Python, Qt, Pillow, `grim`, or screenshot capture.

Requirements and limitations:

- Requires Hyprland with Lua keybind submaps and `hl.timer` support (verified
  live on Hyprland 0.57.2).
- Live zoom is runtime-only; a config reload restores `1.0`. The saved max
  zoom persists across reloads.
- Adjustment targets the focused monitor through Hyprland’s built-in
  magnifier.

## Waybar scaling

`waybar-scale.py` scales Waybar CSS and prepends the autotheme palette.

Inputs:

- `~/.config/waybar/style.css`
- `~/.cache/autotheme/waybar.css`
- `~/.cache/waybar/style.css` (output)

Behavior:

1. Read the focused monitor scale.
2. Compute `ratio = 1.5 / current_scale`.
3. Scale every `Npx` value in `style.css` by `ratio`.
4. Read the generated palette; use the built-in neutral fallback if missing.
5. Write the palette plus scaled CSS to the cache.
6. `start` executes `waybar -s ~/.cache/waybar/style.css`.
7. `apply` sends `SIGUSR2` to Waybar.

Limitations:

- Plain `waybar` without `-s ~/.cache/waybar/style.css` leaves `@` tokens
  undefined.
- Requires a running Hyprland.
- Output write is not atomic, but reload occurs after the process exits.
- Fallback palette is not wallpaper-derived.

## Workspace scripts

All scripts dispatch Lua code strings to `hyprctl`.

### `switch_workspace.sh next|prev`

- Reads `hyprctl -j activeworkspace` and `-j workspaces`.
- Keeps positive workspace IDs with `windows > 0`.
- `next`: next higher ID, wrapping to the first.
- `prev`: next lower ID, wrapping to the last.
- Dispatches:
  ```bash
  hyprctl dispatch "hl.dsp.focus({ workspace = <id> })"
  ```

### `circular_workspace.sh`

- Parses text output from `hyprctl activeworkspace` and `hyprctl workspaces`.
- Keeps numeric workspace IDs.
- Selects the next higher ID, wrapping to the lowest.
- Writes `hyprctl` output to `/tmp/hypr_silent`.

### `increase_workspace.sh`

- Reads the maximum existing workspace ID with `jq`.
- Focuses `max + 1`, creating it.

### `delete_and_shift_workspaces.sh`

- Requires `jq`.
- Maps existing sorted workspace IDs to `1..N`.
- Moves every client to its mapped workspace.
- Refocuses the mapped current workspace.
- Sends `SIGUSR1` to Waybar.

Waybar’s documented CSS/config reload signal is `SIGUSR2`; `SIGUSR1` is normally
a visibility toggle. The refresh behavior of this script is therefore not
guaranteed.

## Power menu

`power-menu.sh`:

- Builds a Wofi dmenu with Lock, Sleep, Restart, Shutdown.
- Logs the selection to `/tmp/power-menu.log`.
- Lock:
  - Plays `~/Downloads/close.wav` with `mpv`.
  - Starts `hyprlock`.
  - Waits 2.5 seconds.
  - Plays `~/Downloads/open.wav`.
- Sleep:
  - Plays the close sound.
  - Starts `hyprlock`.
  - Waits 0.5 seconds.
  - Runs `systemctl suspend`.
- Restart/Shutdown:
  - `systemctl reboot` / `poweroff`.

Dependencies: `wofi`, `mpv`, `hyprlock`, `systemctl`, sound files.

## Close confirmation

`confirm_close.sh` handles `SUPER+Q`.

Behavior:

1. Uses `/tmp/confirm_close.lock` to allow one dialog.
2. If a previous instance is alive and its cmdline contains
   `confirm_close.sh`, closes its Wofi prompt and waits; otherwise clears the
   stale lock.
3. Writes its PID to the lock and removes it on exit.
4. Reads `hyprctl activewindow -j`; exits if no active window.
5. Closes Wofi windows immediately.
6. For terminal classes, inspects the terminal process tree:
   - Child with its own children → busy.
   - Direct child not in `fish|bash|zsh|sh|dash|ksh|nu|elvish|kitten|kitty`
     → busy.
7. Busy terminal → Wofi two-button prompt using
   `~/.cache/autotheme/wofi-confirm.css`.
8. `YES` dispatches:
   ```bash
   hyprctl dispatch "hl.dsp.window.close({ window = \"address:<address>\" })"
   ```

Limitations:

- Stale-lock cleanup uses a prompt pattern match.
- Assumes a conventional terminal process tree.
- Does not use `set -e`; individual commands may fail.
- Uses Hyprland 0.56 Lua dispatcher syntax.

## Night light

`night_light_toggle.sh`:

```bash
if pgrep -x "hyprsunset" >/dev/null; then
    killall hyprsunset
else
    hyprsunset -t 3000
fi
```

No persisted state or notification. Bound to `SUPER+N` via an absolute
`/home/aditya` path.

## Compile flags

`compile_flags.txt`:

```text
-I/usr/include/glib-2.0
-I/usr/lib/glib-2.0/include
-I/usr/include/libmount
-I/usr/include/blkid
-I/usr/include/sysprof-6
-pthread
```

Used by clangd for `battery-notify.c`. It does not affect runtime compilation.

## Reproduction

1. Install dependencies from
   [installation-and-package-management.md](installation-and-package-management.md).
2. Stow or copy `hypr/.config/hypr`.
3. Make scripts executable:
   ```bash
   chmod +x ~/.config/hypr/scripts/*.sh ~/.config/hypr/scripts/*.py
   ```
4. Compile the battery notifier:
   ```bash
   ~/.config/hypr/scripts/battery-notify.sh
   ```
5. Start Hyprland and verify:
   ```bash
   pgrep -a battery-notify
   ~/.config/hypr/scripts/waybar-scale.py apply
   ~/.config/hypr/scripts/switch_workspace.sh next
   ```
6. Test the power menu and close confirmation manually.

## Verification

Validated:

- Bash syntax for shell scripts.
- Python syntax for Python scripts.
- Battery notifier source behavior.
- Waybar scaling behavior in the live session.
- Cursor zoom toggle and no-UI adjustment modes: saved-state persistence,
  state guards, step clamping, commit/cancel semantics, and live zoom
  apply/restore behavior.
- Workspace script logic and dispatcher syntax.
- `confirm_close.sh` process-tree logic by inspection.

Not validated:

- Battery notification delivery on hardware thresholds.
- `circular_workspace.sh` and `delete_and_shift_workspaces.sh` under all
  workspace states.
- Power menu sound playback on the reference deployment.
- Night-light toggle visual effect.

## Known limitations

- `power-menu.sh`, `night_light_toggle.sh`, and `lid-sounds/*` hardcode
  `/home/aditya` or `/run/user/1000`.
- `delete_and_shift_workspaces.sh` uses `SIGUSR1` for Waybar even though
  `SIGUSR2` is the documented reload signal.
- `increase_workspace.sh` assumes numeric workspace IDs and `jq`.
- `circular_workspace.sh` parses human-readable `hyprctl` output.
- `ui-scale.py` requires a live Hyprland socket.
- `zoom_toggle.sh` requires Hyprland Lua submaps and `hl.timer`; the live zoom
  factor remains runtime-only.
- The battery notifier has no unit file.

## Related documentation

- [hyprland-configuration.md](hyprland-configuration.md)
- [waybar-status-bar.md](waybar-status-bar.md)
- [terminal-shell-and-prompt.md](terminal-shell-and-prompt.md)
- [notifications-gtk-and-lock-screen.md](notifications-gtk-and-lock-screen.md)
