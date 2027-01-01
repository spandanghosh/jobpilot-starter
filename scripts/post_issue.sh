#!/usr/bin/env bash
# Post a GitHub issue that GitHub emails to the repo owner (mention + assignee).
# usage: post_issue.sh <title_file> <body_file>     needs GH_TOKEN, OWNER, RUN_URL in env
# Fallbacks: label missing -> post without label; assignee rejected -> post without assignee.
set -uo pipefail
TITLE_FILE="$1"; BODY_FILE="$2"
if [ ! -s "$TITLE_FILE" ] || [ ! -s "$BODY_FILE" ]; then
  echo "::warning::nothing to post ($TITLE_FILE / $BODY_FILE missing)"; exit 0
fi
TITLE="$(head -1 "$TITLE_FILE")"
BODY="$(mktemp)"
# GitHub rejects bodies over 65,536 characters: keep the top of the report and say where the rest is
{ printf "@%s\n\n" "$OWNER"; head -c 60000 "$BODY_FILE"
  if [ "$(wc -c < "$BODY_FILE")" -gt 60000 ]; then printf "\n\n(report cut to fit: the full list is in the run files)"; fi
  printf "\n\n---\nRun log and files: %s\n" "${RUN_URL:-}"; } > "$BODY"
gh label create jobpilot-report --color 0E8A16 --description "jobpilot updates" --force >/dev/null 2>&1 || true
gh issue create --title "$TITLE" --body-file "$BODY" --assignee "$OWNER" --label jobpilot-report \
  || gh issue create --title "$TITLE" --body-file "$BODY" --assignee "$OWNER" \
  || gh issue create --title "$TITLE" --body-file "$BODY" \
  || { echo "::error::could not post the report issue"; exit 1; }

# keep the issue list short: close report issues older than 3 days (emails already went out)
CUTOFF="$(date -u -d '3 days ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
if [ -n "$CUTOFF" ]; then
  gh issue list --label jobpilot-report --state open --limit 100 --json number,createdAt \
    --jq ".[] | select(.createdAt < \"$CUTOFF\") | .number" 2>/dev/null \
    | while read -r n; do gh issue close "$n" --comment "Closed automatically (older than 3 days)." >/dev/null 2>&1 || true; done
fi
