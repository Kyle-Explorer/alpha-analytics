#!/usr/bin/env bash
# GitHub only. Never source the application's .env on a dispatch host.
set -euo pipefail
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
export GH_PROMPT_DISABLED=1
repo="${GITHUB_REPOSITORY:-Kyle-Explorer/alpha-analytics}"
case "${1:-}" in
  ""|--dry-run) ;;
  *) echo "Usage: $0 [--dry-run]" >&2; exit 2 ;;
esac
token_file="${ALPHA_GH_TOKEN_FILE:-$HOME/.config/alpha-analytics/actions-token}"
if [[ -f "$token_file" ]]; then
  GH_TOKEN="$(cat "$token_file")"
  export GH_TOKEN
  [[ -n "$GH_TOKEN" ]] || { echo "Empty actions-token" >&2; exit 1; }
fi
# Only successful runs suppress a retry. Ignore analysis and wrapper workflows.
# Fail closed if we cannot inspect GitHub. Turso arbitrates simultaneous callers.
decision="$(gh api "repos/$repo/actions/workflows/collect.yml/runs?branch=main&per_page=30" --jq '
  if any(.workflow_runs[]; .status != "completed") then "busy"
  elif any(.workflow_runs[]; .conclusion == "success" and
      (now - (.run_started_at | fromdateiso8601)) < 1800) then "recent"
  else "dispatch" end')"
printf '%s %s %s\n' "$(date -u '+%FT%TZ')" "$repo" "$decision"
case "$decision" in
  busy|recent) exit 0 ;;
  dispatch) [[ "${1:-}" != --dry-run ]] || exit 0 ;;
  *) exit 1 ;;
esac
gh workflow run collect.yml --repo "$repo" --ref main
