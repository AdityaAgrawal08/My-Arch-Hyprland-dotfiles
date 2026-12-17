#!/usr/bin/env bash
# Toggle Hyprland's built-in cursor zoom (magnifier around the pointer).
# Usage: zoom_toggle.sh [factor]   (default: 2.0, 1.0 = off)

set -euo pipefail

target="${1:-2.0}"
if ! [[ "$target" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  echo "zoom_toggle: factor must be a number >= 1.0" >&2
  exit 2
fi

# hl.get_config reads the live cursor:zoom_factor (1.0 means zoom off);
# hl.config applies the new value without spawning a separate lookup.
hyprctl eval "
local current = hl.get_config('cursor.zoom_factor') or 1.0
local next = (current > 1.0 + 1e-6) and 1.0 or ${target}
hl.config({ cursor = { zoom_factor = next } })
" >/dev/null
