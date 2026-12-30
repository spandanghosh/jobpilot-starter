#!/usr/bin/env bash
# Owner only: replace the template repository's files with a fresh clean export, as ONE new commit
# (history kept, so every copy can update from it). The leak gate runs inside the export.
# usage: scripts/publish_template.sh <template clone dir> <commit message>
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:?template clone dir}"; MSG="${2:-Update from jobpilot}"
EXP="$(mktemp -d)/export"
if ! OUT=$(bash "$SRC/scripts/export_template.sh" "$EXP" 2>&1); then echo "$OUT"; echo "PUBLISH STOPPED"; exit 1; fi
cd "$DEST"
find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
(cd "$EXP" && tar --exclude=.git -cf - .) | tar -xf -
git add -A
if git diff --cached --quiet; then echo "UP_TO_DATE"; exit 0; fi
git -c user.name="jobpilot" -c user.email="jobpilot@users.noreply.github.com" commit -q -m "$MSG"
echo "PUBLISHED"
