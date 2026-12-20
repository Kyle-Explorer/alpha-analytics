#!/usr/bin/env bash
# Trigger GitHub Actions collector (when native schedule is delayed or dropped).
# Requires: gh auth login (repo scope) OR GITHUB_TOKEN with workflow scope.
set -euo pipefail
REPO="${GITHUB_REPOSITORY:-Kyle-Explorer/alpha-analytics}"
gh workflow run "Alpha collector schedule" --repo "$REPO" --ref main
echo "Dispatched Alpha collector schedule on $REPO"