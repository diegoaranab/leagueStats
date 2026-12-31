#!/usr/bin/env bash
# Sourced by production and read-only preview before any output is removed.
set -euo pipefail

matrix=(--regions $DATA_REGIONS --tiers $DATA_TIERS --windows $DATA_WINDOWS --lanes $DATA_LANES)
snapshot_root="${RUNNER_TEMP}/production-data-snapshot"
pages_root="${RUNNER_TEMP}/pages-production-data"
previous_root=""
snapshot_valid=false
base=missing
mkdir "$snapshot_root"

# A network/authentication failure must never be interpreted as first use.
if git ls-remote --exit-code --heads origin production-data > "${RUNNER_TEMP}/production-data-ref"; then
  depth=()
  shallow="$(git rev-parse --is-shallow-repository)"
  if [[ "$shallow" == true ]]; then depth=(--depth=1); fi
  git fetch --no-tags "${depth[@]}" origin production-data:refs/remotes/origin/production-data
  base="$(git rev-parse refs/remotes/origin/production-data)"
  git archive refs/remotes/origin/production-data | tar -x -C "$snapshot_root"
  if python3 .github/scripts/validate-production-data.py --previous --root "$snapshot_root/data" "${matrix[@]}"; then
    previous_root="$snapshot_root/data"
    snapshot_valid=true
  else
    status=$?
    if [[ "$status" != 3 ]]; then exit "$status"; fi
    echo "::warning::The production-data snapshot is invalid"
  fi
else
  lookup_status=$?
  if [[ "$lookup_status" != 2 ]]; then
    echo "Cannot retrieve production-data" >&2
    exit "$lookup_status"
  fi
  echo "The production-data branch does not exist yet"
fi

if [[ "$snapshot_valid" == "false" && -n "${PAGES_BASE_URL:-}" ]]; then
  if python3 .github/scripts/recover-pages-data.py --base-url "$PAGES_BASE_URL" \
    --output-root "$pages_root" "${matrix[@]}"; then
    if python3 .github/scripts/validate-production-data.py --previous --root "$pages_root" "${matrix[@]}"; then
      previous_root="$pages_root"
    else
      status=$?
      if [[ "$status" != 3 ]]; then exit "$status"; fi
      echo "::warning::Deployed Pages recovery was unavailable or invalid"
    fi
  else
    echo "::warning::Deployed Pages recovery was unavailable or invalid"
  fi
fi

if [[ -n "$previous_root" ]]; then
  previous_pin="$(bash .github/scripts/matrix-digest.sh "$previous_root")"
  echo "previous_digest=${previous_pin#digest=}" >> "$GITHUB_OUTPUT"
fi
echo "base=$base" >> "$GITHUB_OUTPUT"
echo "PREVIOUS_ROOT=$previous_root" >> "$GITHUB_ENV"
