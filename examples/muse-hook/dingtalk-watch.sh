#!/usr/bin/env bash
# Muse hook polling script for dingtalk-muse-bridge.
# Register it as a Muse event hook (poll every ~5s) with the prompt in
# hook-prompt.md. It keeps the Stream listener alive and wakes a worker
# when owner messages are queued.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
BASE=${DINGTALK_BRIDGE_DIR:-$HOME/workspace/dingtalk-bridge}
STATE=$BASE/state
mkdir -p "$STATE"
NOW=$(date +%s)

# Keeper: start the Stream listener if config exists and it is not running.
if [ -f "$BASE/data/config.json" ]; then
  PID=""
  [ -f "$STATE/listener.pid" ] && PID=$(cat "$STATE/listener.pid" 2>/dev/null || true)
  ALIVE=0
  if [ -n "$PID" ] && [ -r "/proc/$PID/cmdline" ] && tr '\0' ' ' < "/proc/$PID/cmdline" | grep -q "dingtalk-bridge/listener.py"; then
    ALIVE=1
  fi
  if [ "$ALIVE" = "0" ]; then
    nohup "$BASE/venv/bin/python" "$BASE/listener.py" >> "$STATE/listener.log" 2>&1 &
    echo $! > "$STATE/listener.pid"
    log "listener_started" "{\"pid\":$!}"
  fi
fi

# Wake on queued messages.
if [ -f "$STATE/pending.json" ]; then
  COUNT=$(python3 -c "import json; d=json.load(open('$STATE/pending.json')); print(len(d) if isinstance(d,list) else 0)" 2>/dev/null || echo 0)
  if [ "${COUNT:-0}" -gt 0 ] 2>/dev/null; then
    wake "dingtalk_message" "{\"count\":$COUNT}"
    exit 0
  fi
fi

# Alert (hourly) if listener heartbeat is stale while config exists.
if [ -f "$BASE/data/config.json" ] && [ -f "$STATE/heartbeat" ]; then
  HB=$(cat "$STATE/heartbeat" 2>/dev/null || echo 0)
  AGE=$((NOW - HB))
  if [ "$AGE" -gt 180 ]; then
    LAST=0
    [ -f "$STATE/stale_alerted_at" ] && LAST=$(cat "$STATE/stale_alerted_at" 2>/dev/null || echo 0)
    if [ $((NOW - LAST)) -gt 3600 ]; then
      echo "$NOW" > "$STATE/stale_alerted_at"
      wake "dingtalk_listener_stale" "{\"heartbeat_age_secs\":$AGE}"
      exit 0
    fi
  fi
fi

silent "no dingtalk messages" '{}'
