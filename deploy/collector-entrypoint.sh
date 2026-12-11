#!/bin/sh
set -eu

INTERVAL="${COLLECT_INTERVAL_S:-60}"
case "$INTERVAL" in
    ''|*[!0-9]*)
        echo "Invalid COLLECT_INTERVAL_S '$INTERVAL', falling back to 60s" >&2
        INTERVAL=60
        ;;
esac
if [ "$INTERVAL" -lt 5 ]; then
    INTERVAL=5
fi

OUT_PATH="${HUB_OUTPUT:-/data/data.json}"

stop=0
sleep_pid=""

handle_term() {
    stop=1
    if [ -n "$sleep_pid" ]; then
        kill -TERM "$sleep_pid" 2>/dev/null || true
    fi
}

trap handle_term TERM INT

while [ "$stop" -eq 0 ]; do
    python3 /app/homelab_hub_collect.py --out "$OUT_PATH" || echo "collector run failed (will retry)" >&2
    [ "$stop" -eq 0 ] || break
    sleep "$INTERVAL" &
    sleep_pid=$!
    wait "$sleep_pid" 2>/dev/null || true
    sleep_pid=""
done
