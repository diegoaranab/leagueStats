#!/usr/bin/env bash
# Sourced by the refresh steps. A standalone generation may omit restoration.
recovery=()
if [[ -n "${PRODUCTION_BASE:-}" ]]; then
  if [[ "$PRODUCTION_BASE" != missing ]]; then
    [[ "$PRODUCTION_BASE" =~ ^[0-9a-f]{40}$ ]]
    recovery+=(--revision "$PRODUCTION_BASE")
  fi
  if [[ -n "$PREVIOUS_ROOT" || -n "$PREVIOUS_DIGEST" ]]; then
    [[ -n "$PREVIOUS_ROOT" && -n "$PREVIOUS_DIGEST" ]]
    bash .github/scripts/matrix-digest.sh "$PREVIOUS_ROOT" "$PREVIOUS_DIGEST"
    recovery+=(--previous-root "$PREVIOUS_ROOT")
  fi
fi
