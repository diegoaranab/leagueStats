#!/usr/bin/env bash
# Pin both paths and bytes across artifact transfers, including the manifest.
set -euo pipefail
cd "$1"
test -s manifest.json
export LC_ALL=C
digest=$(find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
if [[ $# == 2 && "$digest" != "$2" ]]; then
  echo "Matrix differs from the validated artifact" >&2
  exit 1
fi
echo "digest=$digest"
