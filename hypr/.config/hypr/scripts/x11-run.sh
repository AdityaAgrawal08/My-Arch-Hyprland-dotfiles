#!/usr/bin/env bash
# Run a GUI app through XWayland so arbitrary window sizing works.
# Chromium/Electron may additionally need: --ozone-platform=x11

set -euo pipefail

if (( $# == 0 )); then
  echo "usage: x11-run.sh COMMAND [ARGS...]" >&2
  exit 1
fi

exec env \
  GDK_BACKEND=x11 \
  QT_QPA_PLATFORM=xcb \
  MOZ_ENABLE_WAYLAND=0 \
  ELECTRON_OZONE_PLATFORM_HINT=x11 \
  SDL_VIDEODRIVER=x11 \
  WINIT_UNIX_BACKEND=x11 \
  "$@"
