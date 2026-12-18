#!/usr/bin/env bash
# Print steps to shrink and upload production SQLite to Turso (manual — do not auto-run upload).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DB="${ROOT}/data/alpha_analytics.db"

echo "=== Alpha Analytics → Turso migration (manual steps) ==="
echo
echo "1) Optional: prune old score history (latest score tables unchanged):"
echo "   cd ${ROOT} && PYTHONPATH=. ./.venv/bin/python scripts/prune_score_history.py --apply"
echo
echo "2) Compact local database:"
echo "   sqlite3 \"${DB}\" 'VACUUM;'"
echo
echo "3) After empty/test Turso validation passes, upload production file:"
echo "   turso db create alpha-analytics --from-file \"${DB}\""
echo
echo "4) Point GitHub Actions secrets and local verification exports at the new DB URL/token."
echo "   Do NOT add .env to git — keep TURSO_* in repo Secrets / local .env only."
echo
echo "Current local DB size:"
if [[ -f "${DB}" ]]; then
  ls -lh "${DB}"
else
  echo "  (no file at ${DB})"
fi