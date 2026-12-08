#!/usr/bin/env bash
# Force the focused window to an exact size.
# Usage: force-size.sh WIDTH HEIGHT
#        force-size.sh WxH
#        force-size.sh            # prompt with wofi

set -euo pipefail

addr=$(hyprctl activewindow -j | jq -r '.address // empty')
if [[ -z "$addr" ]]; then
  echo "force-size: no active window" >&2
  exit 1
fi

if (( $# == 0 )); then
  command -v wofi >/dev/null || {
    echo "force-size: wofi not found; pass WIDTH HEIGHT" >&2
    exit 1
  }

  # Includes deliberately tiny sizes. The window is left floating, so you can
  # keep mouse-resizing it after picking an exact size.
  choice=$(printf '%s\n' \
    120x90 160x120 200x150 240x180 320x240 400x300 480x360 512x384 \
    640x480 720x480 800x600 960x540 1024x768 1152x864 1280x720 \
    1366x768 1440x900 1600x900 1920x1080 |
    wofi --dmenu --prompt 'Size (pick or type WxH):') || exit 0

  choice=${choice// /}
  choice=${choice//X/x}
  [[ -n "$choice" ]] || exit 0
  [[ "$choice" == *x* ]] || {
    echo "force-size: expected WxH" >&2
    exit 1
  }

  set -- "${choice%x*}" "${choice#*x}"
elif (( $# == 1 )) && [[ "$1" == *[xX]* ]]; then
  choice=${1//X/x}
  set -- "${choice%x*}" "${choice#*x}"
fi

if (( $# != 2 )) ||
   [[ ! "$1" =~ ^[0-9]+$ || ! "$2" =~ ^[0-9]+$ ]]; then
  echo "usage: force-size.sh WIDTH HEIGHT" >&2
  exit 1
fi

w=$1
h=$2

hyprctl eval "local win = 'address:${addr}'; hl.dispatch(hl.dsp.window.fullscreen_state({ internal = 0, client = 0, action = 'set', window = win })); hl.dispatch(hl.dsp.window.float({ action = 'enable', window = win })); hl.dispatch(hl.dsp.window.resize({ x = ${w}, y = ${h}, relative = false, window = win }))"
