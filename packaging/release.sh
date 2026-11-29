#!/bin/bash
# Usage: packaging/release.sh 1.0.1 "What changed" "Another change"
# Bumps the version the app checks, commits and pushes -> every Reel Builder shows "Update available".
set -e
cd "$(dirname "$0")/.."
V="$1"; shift
python3 - "$V" "$@" <<'PY'
import json, sys
v, notes = sys.argv[1], sys.argv[2:]
json.dump({"version": v, "notes": notes or ["Improvements"]}, open("reelbuilder/version.json", "w"), indent=2)
PY
git add -A && git commit -q -m "Reel Builder $V: ${*:-update}" && git tag "v$V" && git push -q && git push -q --tags
echo "Released $V"
