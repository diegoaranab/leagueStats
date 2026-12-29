#!/usr/bin/env bash
# Prepare a detached copy. Only the scheduled writer can commit its active file.
set -euo pipefail

filename="$(PYTHONPATH=tools/scraper/src python -m loltee_scraper.ranked_season)"
root="${RUNNER_TEMP}/difficulty-history"
git fetch --no-tags origin refs/heads/difficulty-history
base="$(git rev-parse FETCH_HEAD)"
git worktree add --detach "$root" "$base"

# A missing new season is normal. A missing archive or a deleted state file is not.
if [[ ! -f "$root/difficulty-history.json" || -L "$root/$filename" ]]; then
  echo "Invalid difficulty history checkout" >&2
  exit 1
fi
if [[ ! -f "$root/$filename" ]]; then
  previous="$(git -C "$root" log -1 --format=%H -- "$filename")"
  if [[ -n "$previous" || -e "$root/$filename" ]]; then
    echo "Refusing to reinitialize missing or invalid $filename" >&2
    exit 1
  fi
  echo "Starting independent history for $filename"
fi

echo "HISTORY_FILE=$root/$filename" >> "$GITHUB_ENV"
echo "base=$base" >> "$GITHUB_OUTPUT"
