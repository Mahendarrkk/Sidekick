#!/usr/bin/env bash
# Single-instance launcher. If already running, bring it forward.
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
LOCK="${XDG_RUNTIME_DIR:-/tmp}/sidekick.lock"
if ! flock -n "$LOCK" true 2>/dev/null; then
  xdotool search --name '^Sidekick$' windowactivate 2>/dev/null; exit 0
fi
export SIDEKICK_WIN="$(xdotool getactivewindow 2>/dev/null)"
export SIDEKICK_SHOT="/tmp/sidekick_start.png"
scrot -o "$SIDEKICK_SHOT" 2>/dev/null
LOGDIR="$HOME/.cache/sidekick"; mkdir -p "$LOGDIR"
[ "$(stat -c %s "$LOGDIR/stderr.log" 2>/dev/null || echo 0)" -gt 1000000 ] && : > "$LOGDIR/stderr.log"
PY="$HOME/sidekick/venv/bin/python"; [ -x "$PY" ] || PY="$(command -v python3)"
exec "$PY" "$DIR/sidekick.py" 2>>"$LOGDIR/stderr.log"
