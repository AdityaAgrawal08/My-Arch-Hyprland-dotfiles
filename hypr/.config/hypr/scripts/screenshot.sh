#!/usr/bin/env bash
#
# Take a screenshot named screenshot(<n>).png, where <n> is one more than the
# highest number already present in the destination directory.
#
# Only one capture may run at a time. A new request terminates the previous
# capture (including an open slurp selection) before starting.
#
# Extra arguments are forwarded to hyprshot, e.g.:
#   screenshot.sh -m region
#   screenshot.sh -m output -m active

set -euo pipefail

# Run in our own session/process group so a newer invocation can terminate
# this one together with hyprshot and slurp.
if [[ ${HYPRSHOT_SESSION:-0} != 1 ]]; then
  exec setsid env HYPRSHOT_SESSION=1 "$0" "$@"
fi

# Resolve the destination with the same precedence hyprshot uses:
# HYPRSHOT_DIR > XDG_PICTURES_DIR > xdg-user-dir PICTURES > ~/Pictures.
dir="${HYPRSHOT_DIR:-${XDG_PICTURES_DIR:-}}"
if [[ -z $dir ]]; then
  if command -v xdg-user-dir >/dev/null 2>&1; then
    dir="$(xdg-user-dir PICTURES 2>/dev/null || true)"
  fi
fi
dir="${dir:-$HOME/Pictures}"

# Expand a literal leading "~" (possible when set from a config file).
case $dir in
  "~") dir="$HOME" ;;
  "~/"*) dir="$HOME/${dir#\~/}" ;;
esac

mkdir -p -- "$dir"

# Keep the stored target path stable regardless of the caller's cwd.
if command -v realpath >/dev/null 2>&1; then
  dir="$(realpath -- "$dir")"
else
  dir="$(cd -- "$dir" && pwd -P)"
fi

runtime_dir="${XDG_RUNTIME_DIR:-/tmp}"
state_dir="$runtime_dir/hyprshot-screenshot-${UID}"
mkdir -p -- "$state_dir"
state_file="$state_dir/active.pid"
lock_file="$state_dir/manage.lock"

self_pid=$$

# Remove our state on normal exit or termination, but never remove a newer
# invocation's state.
cleanup() {
  local owner=""
  if [[ -r $state_file ]]; then
    read -r owner _ < "$state_file" || true
  fi
  if [[ ${owner:-} == "$self_pid" ]]; then
    rm -f -- "$state_file"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Management lock: held only while stopping the old capture, choosing the next
# number, and starting this capture. It is released before the capture runs,
# so new requests never queue behind an open selection.
exec 8>"$lock_file"
flock 8

remove_incomplete_png() {
  local file=${1:-}
  [[ -n $file && -f $file ]] || return 0

  # A complete PNG ends with the IEND chunk. A capture killed mid-write does
  # not, so discard it instead of leaving a corrupt screenshot behind.
  if ! tail -c 12 -- "$file" 2>/dev/null | grep -q 'IEND'; then
    rm -f -- "$file" 2>/dev/null || true
  fi
}

stop_previous() {
  local old_pid="" old_target="" old_cmd="" old_pgid=""

  [[ -r $state_file ]] || return 0
  { read -r old_pid; read -r old_target; } < "$state_file" || true

  if [[ $old_pid =~ ^[0-9]+$ ]] && (( old_pid != self_pid )) && [[ -r /proc/$old_pid/cmdline ]]; then
    old_cmd="$(tr '\0' ' ' < "/proc/$old_pid/cmdline" 2>/dev/null || true)"
    if [[ $old_cmd == *screenshot.sh* ]]; then
      old_pgid="$(ps -o pgid= -p "$old_pid" 2>/dev/null | tr -d ' ')"
      if [[ $old_pgid == "$old_pid" ]]; then
        # The old wrapper is a session leader: terminate the whole group.
        kill -TERM -- "-$old_pid" 2>/dev/null || true
        for ((i = 0; i < 10; i++)); do
          kill -0 -- "-$old_pid" 2>/dev/null || break
          sleep 0.05
        done
        kill -KILL -- "-$old_pid" 2>/dev/null || true
      else
        # Fallback for an instance not started as a session leader.
        pkill -TERM -P "$old_pid" 2>/dev/null || true
        kill -TERM "$old_pid" 2>/dev/null || true
        sleep 0.2
        pkill -KILL -P "$old_pid" 2>/dev/null || true
        kill -KILL "$old_pid" 2>/dev/null || true
      fi
    fi
  fi

  # The old process is gone now; keep its file only if it is a complete PNG.
  remove_incomplete_png "$old_target"
  rm -f -- "$state_file"
}

stop_previous

# Choose the next number.
max=0
shopt -s nullglob
for file in "$dir"/screenshot*.png; do
  name="${file##*/}"
  if [[ $name =~ ^screenshot\(([0-9]+)\)\.png$ ]]; then
    number=$((10#${BASH_REMATCH[1]}))
    if (( number > max )); then
      max=$number
    fi
  fi
done

next=$((max + 1))
final="$dir/screenshot($next).png"

# Claim active status before the capture starts.
printf '%s\n%s\n' "$self_pid" "$final" > "$state_file"

# Start hyprshot without the management lock descriptor. It stays in our
# process group, so a later invocation can terminate it and slurp together.
status=0
(
  exec 8>&-
  exec hyprshot -o "$dir" -f "screenshot($next).png" "$@"
) &
capture_pid=$!

# The capture is recorded and running; let a new request take over immediately.
exec 8>&-

wait "$capture_pid" || status=$?

# hyprshot's parent can exit before its background save creates the file.
for ((attempt = 0; attempt < 20; attempt++)); do
  [[ -e $final ]] && break
  sleep 0.1
done

# A saved file is success even if hyprshot's parent exited non-zero after its
# background save (it commonly does when hyprpicker is not running).
if [[ -e $final ]]; then
  exit 0
fi
exit "$status"
