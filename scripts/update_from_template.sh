#!/usr/bin/env bash
# Bring the template's latest engine files into this copy, on a new branch. Never touches me/,
# data/inbox.jsonl, config.local.yaml, your profiles or your workflow files.
# usage: scripts/update_from_template.sh <template git URL or path> [branch name]
# Prints the branch name on success, "UP_TO_DATE" if nothing changed.
set -euo pipefail
SRC="${1:?template URL or path}"
BR="${2:-jobpilot-update-$(date -u +%Y%m%d%H%M%S)}"
ENGINE=(jobpilot tests packs scripts examples templates requirements.txt pyproject.toml
        README.md SETUP.md CLAUDE.md .claude/skills .github/ISSUE_TEMPLATE data/target_companies.yaml data/healthcare_companies.yaml)
git fetch -q --depth 1 "$SRC" main:refs/remotes/template/main
git checkout -q -B "$BR"
# the forms need the form reader (.github/workflows/intake.yml), which an update can't add by itself:
# without it, a filled form would just sit in an issue, so the forms come only once it's there
if [ ! -f .github/workflows/intake.yml ]; then
  keep=(); for p in "${ENGINE[@]}"; do [ "$p" = .github/ISSUE_TEMPLATE ] || keep+=("$p"); done; ENGINE=("${keep[@]}")
fi
for p in "${ENGINE[@]}"; do
  if git cat-file -e "template/main:$p" 2>/dev/null; then
    git rm -r -q --cached --ignore-unmatch -- "$p" >/dev/null   # files removed upstream go too
    rm -rf -- "$p"
    git checkout template/main -- "$p"
  fi
done
if git diff --cached --quiet; then
  git checkout -q - && git branch -q -D "$BR"
  echo "UP_TO_DATE"; exit 0
fi
git -c user.name="jobpilot-update" -c user.email="github-actions[bot]@users.noreply.github.com" \
  commit -q -m "jobpilot update from template"
echo "$BR"
