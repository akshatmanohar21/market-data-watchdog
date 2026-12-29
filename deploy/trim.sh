#!/usr/bin/env bash
# Keep disk use bounded. Run by hand or from cron on the host; the app never calls it.
#   deploy/trim.sh [days] [keep_lines]      defaults: 3 days, 200000 lines
# 1. deletes rows from the trades table older than <days> (uses trades_traded_at_idx)
# 2. cuts data/live_<symbol>.jsonl down to its last <keep_lines> lines
# It does not touch runs, incidents, alerts, scores, the schema or the recording.
set -euo pipefail
DAYS="${1:-3}"; KEEP="${2:-200000}"
[[ "$DAYS" =~ ^[0-9]+$ ]] && [ "$DAYS" -ge 1 ] || { echo "days must be a whole number >= 1" >&2; exit 2; }
[[ "$KEEP" =~ ^[0-9]+$ ]] && [ "$KEEP" -ge 1000 ] || { echo "keep_lines must be a whole number >= 1000" >&2; exit 2; }
cd "$(dirname "$0")/.."

# one run at a time (cron could overlap if a delete is slow)
if command -v flock >/dev/null; then exec 9>/tmp/watchdog-trim.lock; flock -n 9 || { echo "trim already running"; exit 0; }; fi

deleted=$(docker compose exec -T db psql -U watchdog -d watchdog -tAc \
  "WITH d AS (DELETE FROM trades WHERE traded_at < now() - interval '$DAYS days' RETURNING 1) SELECT count(*) FROM d")

LOG=$(ls data/live_*.jsonl 2>/dev/null | head -1 || true); cut=0
if [ -n "$LOG" ]; then
  lines=$(wc -l < "$LOG")
  if [ "$lines" -gt "$KEEP" ]; then
    # the app holds this file open in append mode: copy the tail, empty the file, append the tail back
    tail -n "$KEEP" "$LOG" > "$LOG.tmp"; : > "$LOG"; cat "$LOG.tmp" >> "$LOG"; rm -f "$LOG.tmp"
    cut=$((lines - KEEP))
  fi
fi
echo "$(date -u +%FT%TZ) trim: deleted $deleted trades older than ${DAYS}d; cut $cut log lines (keeping up to $KEEP)"
