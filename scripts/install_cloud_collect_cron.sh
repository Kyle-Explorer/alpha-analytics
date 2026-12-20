#!/usr/bin/env bash
# Install UTC crontab entries that dispatch GitHub collector (fallback when GitHub schedule is silent).
# Requires: gh auth login with workflow scope. Mac must be awake at tick times.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MARKER="# alpha-analytics cloud collect"
TMP="$(mktemp)"
(crontab -l 2>/dev/null | grep -v "$MARKER" | grep -v "trigger_cloud_collect.sh" || true) >"$TMP"
{
  cat "$TMP"
  echo "$MARKER"
  echo "17,47 * * * * TZ=UTC $ROOT/scripts/trigger_cloud_collect.sh >>$ROOT/logs/cloud_trigger_cron.log 2>&1"
} | crontab -
rm -f "$TMP"
mkdir -p "$ROOT/logs"
echo "Installed UTC crontab 17,47 * * * * -> scripts/trigger_cloud_collect.sh"
crontab -l | grep -A1 "$MARKER" || true