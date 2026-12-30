#!/usr/bin/env bash
# Build a clean, shareable copy of jobpilot from the last COMMIT (never uncommitted edits):
# no me/ folder, no personal files, no git history.
# usage: scripts/export_template.sh <target-dir>
# Then: cd <target-dir> && git remote add origin <public-repo-url> && git push -u origin main
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:?usage: export_template.sh <target-dir>}"
if [ -e "$DEST" ] && [ -n "$(ls -A "$DEST" 2>/dev/null)" ]; then echo "target $DEST is not empty"; exit 1; fi
mkdir -p "$DEST"
git -C "$SRC" archive --format=tar HEAD | tar -x -C "$DEST"
rm -f "$DEST/.github/workflows/publish-template.yml"   # owner-only: publishes this template
rm -rf "$DEST/me" "$DEST/config.local.yaml" "$DEST/profile/master_profile.yaml" "$DEST/data/inbox.jsonl"
find "$DEST/data/sponsors" -name '*.csv' -delete 2>/dev/null || true
python3 "$SRC/scripts/leak_check.py" "$DEST" "$SRC" || { echo "export stopped: fix the leak above"; exit 1; }
cd "$DEST"
git init -q -b main
git add -A
git -c user.name="jobpilot" -c user.email="jobpilot@users.noreply.github.com" commit -q -m "jobpilot template"
echo "exported $(git ls-files | wc -l | tr -d ' ') files to $DEST (from HEAD, fresh history, no me/ folder)"
