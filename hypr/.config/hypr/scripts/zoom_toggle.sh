#!/usr/bin/env bash
# Toggle or animate Hyprland's built-in cursor zoom (magnifier around pointer).
#
# Usage:
#   zoom_toggle.sh                 toggle 1.0 <-> saved max (state file)
#   zoom_toggle.sh FACTOR          toggle 1.0 <-> FACTOR (one-off, not saved)
#   zoom_toggle.sh --animate-to F  animate from the live factor to F
#   zoom_toggle.sh --set F         set F immediately (no animation)
#   zoom_toggle.sh --get           print the saved max (default 2.0)
#
# Saved max lives outside the repo:
#   ${XDG_STATE_HOME:-~/.local/state}/hypr/zoom-factor

set -euo pipefail

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/hypr"
STATE_FILE="$STATE_DIR/zoom-factor"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/hypr-zoom-scrubber"
ACTIVE_FILE="$RUNTIME_DIR/active"
DEFAULT_FACTOR="2.0"

is_valid_factor() {
  awk -v v="$1" 'BEGIN { exit !(v ~ /^[0-9]+([.][0-9]+)?$/ && v >= 1.0 && v <= 10.0) }'
}

is_above_one() {
  awk -v v="$1" 'BEGIN { exit !(v > 1.0) }'
}

read_state_factor() {
  local value=""
  # Refuse symlinked or foreign paths and ignore oversized/garbage files.
  if [[ -d "$STATE_DIR" && ! -L "$STATE_DIR" && -O "$STATE_DIR" \
        && -f "$STATE_FILE" && ! -L "$STATE_FILE" && -O "$STATE_FILE" ]]; then
    value=$(head -c 64 "$STATE_FILE" 2>/dev/null | tr -d '[:space:]' || true)
  fi
  if [[ -n "$value" ]] && is_valid_factor "$value" && is_above_one "$value"; then
    # Match the scrubber's range so hand-edited outliers stay in bounds.
    awk -v v="$value" 'BEGIN { if (v < 1.1) v = 1.1; if (v > 5.0) v = 5.0; printf "%.2f", v }'
  else
    printf '%s' "$DEFAULT_FACTOR"
  fi
}

scrubber_active() {
  [[ -f "$ACTIVE_FILE" && ! -L "$ACTIVE_FILE" ]] || return 1
  local pid
  pid=$(tr -dc '0-9' < "$ACTIVE_FILE" 2>/dev/null || true)
  [[ -n "$pid" ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  [[ -r "/proc/$pid/cmdline" ]] || return 1
  tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -qF "zoom_scrubber.py"
}

mode="toggle"
target=""

case "${1:-}" in
  --get)
    read_state_factor
    printf '\n'
    exit 0
    ;;
  --animate-to)
    mode="animate"
    target="${2:-}"
    if ! is_valid_factor "$target"; then
      echo "zoom_toggle: --animate-to needs a factor in 1.0..10.0" >&2
      exit 2
    fi
    ;;
  --set)
    mode="set"
    target="${2:-}"
    if ! is_valid_factor "$target"; then
      echo "zoom_toggle: --set needs a factor in 1.0..10.0" >&2
      exit 2
    fi
    ;;
  "")
    target=$(read_state_factor)
    ;;
  *)
    target="$1"
    if ! is_valid_factor "$target"; then
      echo "zoom_toggle: factor must be a number in 1.0..10.0" >&2
      exit 2
    fi
    ;;
esac

# The scrubber manages its own preview; avoid fighting it from a global bind.
# Internal modes (--animate-to / --set) are used by the scrubber itself.
if [[ "$mode" == "toggle" ]] && scrubber_active; then
  exit 0
fi

# Validate the saved target after any whitespace/format quirks.
if [[ "$mode" != "set" && "$mode" != "animate" ]]; then
  if ! is_valid_factor "$target"; then
    target="$DEFAULT_FACTOR"
  fi
fi

if [[ "$mode" == "set" ]]; then
  lua="
if _G.__zoom_anim then _G.__zoom_anim:set_enabled(false); _G.__zoom_anim = nil end
hl.config({ cursor = { zoom_factor = ${target} } })
"
else
  if [[ "$mode" == "animate" ]]; then
    resolve_target="local target = ${target}"
  else
    resolve_target="local target = (current > 1.0 + 1e-6) and 1.0 or ${target}"
  fi

  # Smooth ~240 ms tween (15 steps x 16 ms) with ease-out cubic. The timer is
  # stored in the Lua globals so overlapping toggles cancel the previous one.
  lua="
local current = hl.get_config('cursor.zoom_factor') or 1.0
${resolve_target}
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
"
fi

hyprctl eval "$lua" >/dev/null
