#!/usr/bin/env bash
# Install/remove only our own entry. No database or project dependencies on this host.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MARKER="# alpha-analytics cloud collect"
case "${1:-}" in
  ""|--remove) ;;
  *) echo "Usage: $0 [--remove]" >&2; exit 2 ;;
esac
case "$ROOT" in
  *"'"*|*"%"*|*$'\n'*) echo "Unsupported cron path" >&2; exit 2 ;;
esac
if [[ "${1:-}" != --remove ]]; then
  mkdir -p "$ROOT/logs"
  "$ROOT/scripts/trigger_cloud_collect.sh" --dry-run
fi
umask 077
tmp="$(mktemp -d)"
trap 'rm -f "$tmp/old" "$tmp/err" "$tmp/new"; rmdir "$tmp"' EXIT
if ! LC_ALL=C crontab -l >"$tmp/old" 2>"$tmp/err"; then
  if ! grep -qi 'no crontab for' "$tmp/err"; then
    cat "$tmp/err" >&2
    exit 1
  fi
fi
awk -v marker="$MARKER" '
  $0 == marker { old = 1; next }
  old && /trigger_cloud_collect[.]sh/ { old = 0; next }
  { old = 0; print }
' "$tmp/old" >"$tmp/new"
if [[ "${1:-}" != --remove ]]; then
  echo "$MARKER" >>"$tmp/new"
  echo "*/5 * * * * '$ROOT/scripts/trigger_cloud_collect.sh' >>'$ROOT/logs/cloud_trigger_cron.log' 2>&1" >>"$tmp/new"
fi
crontab "$tmp/new"
echo "Updated cloud collector cron."
