#!/usr/bin/env bash
# Toggle, animate, or live-adjust Hyprland's built-in cursor zoom.
#
# Usage:
#   zoom_toggle.sh                    toggle 1.0 <-> saved max (state file)
#   zoom_toggle.sh FACTOR             toggle 1.0 <-> FACTOR (one-off, not saved)
#   zoom_toggle.sh --get              print the saved max (default 2.0)
#   zoom_toggle.sh --adjust-start     begin a live adjustment session
#   zoom_toggle.sh --adjust-step ±1   nudge the live preview by one step
#   zoom_toggle.sh --adjust-commit    save preview as default, keep live zoom
#   zoom_toggle.sh --adjust-cancel    restore the pre-session live zoom
#
# SUPER+SHIFT+Z enters a Hyprland keybind submap: Up/Down step the live
# magnifier from the current zoom (or 1x when off), Enter commits, Esc cancels.
# No window, overlay or screenshot is created; the current workspace stays
# visible under Hyprland's zoom.
#
# Saved max lives outside the repo:
#   ${XDG_STATE_HOME:-~/.local/state}/hypr/zoom-factor
# In-progress adjustment state is ephemeral:
#   ${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/hypr-zoom-adjust/session

set -euo pipefail

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/hypr"
STATE_FILE="$STATE_DIR/zoom-factor"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/hypr-zoom-adjust"
SESSION_FILE="$RUNTIME_DIR/session"
LOCK_FILE="$RUNTIME_DIR/lock"
DEFAULT_FACTOR="2.0"
MIN_FACTOR="1.0"
MAX_FACTOR="5.0"
STEP="0.25"

is_decimal() {
  [[ "${1:-}" =~ ^[0-9]+([.][0-9]+)?$ ]]
}

is_valid_toggle_factor() {
  is_decimal "${1:-}" \
    && awk -v v="$1" 'BEGIN { exit !(v >= 1.0 && v <= 10.0) }'
}

read_state_factor() {
  local value="" size=""
  # Refuse symlinked or foreign paths and ignore oversized/garbage files.
  if [[ -d "$STATE_DIR" && ! -L "$STATE_DIR" && -O "$STATE_DIR" \
        && -f "$STATE_FILE" && ! -L "$STATE_FILE" && -O "$STATE_FILE" ]]; then
    size=$(stat -c %s -- "$STATE_FILE" 2>/dev/null || true)
    if [[ "$size" =~ ^[0-9]+$ ]] && (( size > 0 && size <= 64 )); then
      value=$(head -c 64 -- "$STATE_FILE" 2>/dev/null | tr -d '[:space:]' || true)
    fi
  fi
  if [[ -n "$value" ]] && is_valid_toggle_factor "$value"; then
    # Keep hand-edited outliers inside the adjustment range.
    awk -v v="$value" -v lo="$MIN_FACTOR" -v hi="$MAX_FACTOR" \
      'BEGIN { if (v < lo) v = lo; if (v > hi) v = hi; printf "%.2f", v }'
  else
    printf '%s' "$DEFAULT_FACTOR"
  fi
}

ensure_private_dir() {
  local dir="$1"
  if [[ -e "$dir" || -L "$dir" ]]; then
    [[ -d "$dir" && ! -L "$dir" && -O "$dir" ]] || return 1
  else
    (umask 077; mkdir -p -- "$dir") || return 1
  fi
  chmod 700 -- "$dir" 2>/dev/null || true
}

write_saved_factor() {
  local value="$1" tmp
  ensure_private_dir "$STATE_DIR" || return 1
  tmp=$(umask 077; mktemp "$STATE_DIR/.zoom-factor.XXXXXX") || return 1
  if ! printf '%s\n' "$value" > "$tmp" \
      || ! chmod 600 -- "$tmp" \
      || ! mv -f -- "$tmp" "$STATE_FILE"; then
    rm -f -- "$tmp"
    return 1
  fi
}

acquire_adjust_lock() {
  ensure_private_dir "$RUNTIME_DIR" || return 1
  [[ ! -L "$LOCK_FILE" ]] || return 1
  exec 9>>"$LOCK_FILE" || return 1
  flock 9 || return 1
}

read_live_factor() {
  local live=""
  live=$(hyprctl -j getoption cursor:zoom_factor 2>/dev/null \
    | sed -n 's/.*"float"[[:space:]]*:[[:space:]]*\([-0-9.eE+]*\).*/\1/p' \
    | head -n 1 || true)
  if [[ -n "$live" ]] && is_decimal "$live" \
      && awk -v v="$live" 'BEGIN { exit !(v >= 1.0 && v <= 10.0) }'; then
    printf '%s' "$live"
  else
    printf '1.0'
  fi
}

format_preview() {
  awk -v v="$1" -v lo="$MIN_FACTOR" -v hi="$MAX_FACTOR" \
    'BEGIN { if (v < lo) v = lo; if (v > hi) v = hi; printf "%.2f", v }'
}

format_original() {
  awk -v v="$1" -v lo=1.0 -v hi=10.0 \
    'BEGIN { if (v < lo) v = lo; if (v > hi) v = hi; printf "%.4f", v }'
}

SESSION_ORIGINAL=""
SESSION_CURRENT=""

read_session() {
  SESSION_ORIGINAL=""
  SESSION_CURRENT=""
  [[ -f "$SESSION_FILE" && ! -L "$SESSION_FILE" && -O "$SESSION_FILE" ]] || return 1
  local content original current extra size
  size=$(stat -c %s -- "$SESSION_FILE" 2>/dev/null || true)
  [[ "$size" =~ ^[0-9]+$ ]] && (( size > 0 && size <= 64 )) || return 1
  content=$(head -c 64 -- "$SESSION_FILE" 2>/dev/null || true)
  [[ -n "$content" ]] || return 1
  IFS=' ' read -r original current extra <<< "$content" || return 1
  [[ -z "${extra:-}" ]] || return 1
  is_decimal "${original:-}" || return 1
  is_decimal "${current:-}" || return 1
  awk -v o="$original" -v c="$current" \
      -v omin=1.0 -v omax=10.0 -v cmin="$MIN_FACTOR" -v cmax="$MAX_FACTOR" \
      'BEGIN { exit !(o >= omin && o <= omax && c >= cmin && c <= cmax) }' || return 1
  SESSION_ORIGINAL="$original"
  SESSION_CURRENT="$current"
}

write_session() {
  local original="$1" current="$2" tmp
  tmp=$(umask 077; mktemp "$RUNTIME_DIR/.session.XXXXXX") || return 1
  if ! printf '%s %s\n' "$original" "$current" > "$tmp" \
      || ! chmod 600 -- "$tmp" \
      || ! mv -f -- "$tmp" "$SESSION_FILE"; then
    rm -f -- "$tmp"
    return 1
  fi
}

# Smooth ~240 ms ease-out cubic tween, or immediate update for zero-length
# changes. The timer lives in a Lua global so overlapping animations cancel.
run_tween() {
  local target_expr="$1"
  hyprctl eval "
local current = hl.get_config('cursor.zoom_factor') or 1.0
local target = ${target_expr}
local start = current
if _G.__zoom_anim then _G.__zoom_anim:set_enabled(false); _G.__zoom_anim = nil end
if math.abs(target - start) > 1e-4 then
  local steps = 15
  local i = 0
  local timer
  timer = hl.timer(function()
    i = i + 1
    local t = i / steps
    local eased = 1 - (1 - t) ^ 3
    hl.config({ cursor = { zoom_factor = start + (target - start) * eased } })
    if i >= steps then
      timer:set_enabled(false)
      if _G.__zoom_anim == timer then _G.__zoom_anim = nil end
    end
  end, { timeout = 16, type = 'repeat' })
  _G.__zoom_anim = timer
end
" >/dev/null
}

set_live_now() {
  local value="$1"
  hyprctl eval "
if _G.__zoom_anim then _G.__zoom_anim:set_enabled(false); _G.__zoom_anim = nil end
hl.config({ cursor = { zoom_factor = ${value} } })
" >/dev/null
}

adjust_start() {
  acquire_adjust_lock || exit 1
  local live preview original
  live=$(read_live_factor)
  original=$(format_original "$live")
  if awk -v v="$live" 'BEGIN { exit !(v > 1.0 + 1e-6) }'; then
    preview=$(format_preview "$live")
  else
    preview=$(format_preview 1.0)
  fi
  write_session "$original" "$preview" || exit 1
  set_live_now "$preview"
}

adjust_step() {
  local direction="${1:-}" new
  case "$direction" in
    1|-1) ;;
    *)
      echo "zoom_toggle: --adjust-step needs 1 or -1" >&2
      exit 2
      ;;
  esac
  acquire_adjust_lock || exit 1
  read_session || exit 0
  new=$(awk -v v="$SESSION_CURRENT" -v dir="$direction" -v step="$STEP" \
      -v lo="$MIN_FACTOR" -v hi="$MAX_FACTOR" 'BEGIN {
    n = v + dir * step
    if (n < lo) n = lo
    if (n > hi) n = hi
    printf "%.2f", n
  }')
  if [[ "$new" == "$SESSION_CURRENT" ]]; then
    exit 0
  fi
  write_session "$SESSION_ORIGINAL" "$new" || exit 1
  set_live_now "$new"
}

adjust_commit() {
  acquire_adjust_lock || exit 1
  if ! read_session; then
    rm -f -- "$SESSION_FILE"
    exit 0
  fi
  local value="$SESSION_CURRENT"
  if ! write_saved_factor "$value"; then
    rm -f -- "$SESSION_FILE"
    echo "zoom_toggle: could not write saved zoom factor" >&2
    exit 1
  fi
  rm -f -- "$SESSION_FILE"
  set_live_now "$value"
}

adjust_cancel() {
  acquire_adjust_lock || exit 1
  if ! read_session; then
    rm -f -- "$SESSION_FILE"
    exit 0
  fi
  local target
  target=$(format_original "$SESSION_ORIGINAL")
  rm -f -- "$SESSION_FILE"
  run_tween "$target"
}

mode="toggle"
target=""
step_dir=""

case "${1:-}" in
  --get)
    read_state_factor
    printf '\n'
    exit 0
    ;;
  --adjust-start)
    mode="adjust-start"
    ;;
  --adjust-step)
    mode="adjust-step"
    step_dir="${2:-}"
    ;;
  --adjust-commit)
    mode="adjust-commit"
    ;;
  --adjust-cancel)
    mode="adjust-cancel"
    ;;
  "")
    target=$(read_state_factor)
    ;;
  *)
    target="$1"
    if ! is_valid_toggle_factor "$target"; then
      echo "zoom_toggle: factor must be a number in 1.0..10.0" >&2
      exit 2
    fi
    ;;
esac

case "$mode" in
  adjust-start)
    adjust_start
    ;;
  adjust-step)
    adjust_step "$step_dir"
    ;;
  adjust-commit)
    adjust_commit
    ;;
  adjust-cancel)
    adjust_cancel
    ;;
  toggle)
    if ! is_valid_toggle_factor "$target"; then
      target="$DEFAULT_FACTOR"
    fi
    run_tween "(current > 1.0 + 1e-6) and 1.0 or ${target}"
    ;;
esac
