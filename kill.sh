#!/usr/bin/env bash
# Kills ONLY the pid recorded by Sidekick (never an editor that merely has sidekick.py open).
PIDFILE="${XDG_RUNTIME_DIR:-/tmp}/sidekick.pid"
PID="$(cat "$PIDFILE" 2>/dev/null)"
if [ -n "$PID" ] && tr '\0' ' ' < "/proc/$PID/cmdline" 2>/dev/null | grep -q 'sidekick\.py'; then
  kill -TERM "$PID" 2>/dev/null; sleep 0.4
  pkill -KILL -P "$PID" 2>/dev/null; kill -KILL "$PID" 2>/dev/null
  MSG="Sidekick killed"
else
  MSG="Sidekick was not running"
fi
notify-send "Sidekick" "$MSG" 2>/dev/null || echo "$MSG"
