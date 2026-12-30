#!/usr/bin/env bash
# Uploads your personal files as encrypted GitHub Actions secrets. Run from the repo root
# after `gh auth login`. Re-run whenever you edit either file.
set -euo pipefail
REPO="${1:?usage: ./scripts/set_github_secrets.sh <owner>/<repo>}"

for f in profile/master_profile.yaml config.local.yaml; do
  [ -f "$f" ] || { echo "missing $f"; exit 1; }
done
if grep -qiE "example\.com|XXXXXXXXXX" config.local.yaml; then
  echo "config.local.yaml still has placeholder email/phone. Fill them in first."; exit 1
fi

base64 < profile/master_profile.yaml | tr -d '\n' | gh secret set JOBPILOT_PROFILE_B64 --repo "$REPO"
base64 < config.local.yaml          | tr -d '\n' | gh secret set JOBPILOT_LOCAL_CONFIG_B64 --repo "$REPO"
echo "secrets set on $REPO"
echo "optional: gh secret set ANTHROPIC_API_KEY --repo $REPO   (bullet rewording)"
echo "optional: gh secret set HUNTER_API_KEY --repo $REPO      (contact emails)"
