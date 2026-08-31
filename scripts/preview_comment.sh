#!/usr/bin/env bash
# Upsert the one sticky preview comment on a PR. The body comes from stdin
# and the marker line is prepended here. Needs GH_TOKEN and GITHUB_REPOSITORY.
# Usage: preview_comment.sh <pr-number> <<< "body markdown"
set -euo pipefail
export PATH="/opt/homebrew/bin:$PATH"

pr=${1:?usage: preview_comment.sh <pr-number>}
marker="<!-- preview-url -->"
# The marker needs its own line and a blank line after it. A leading HTML
# comment opens an HTML block and GitHub stops rendering markdown there.
body="$marker

$(cat)"

cid=$(gh api --paginate "repos/$GITHUB_REPOSITORY/issues/$pr/comments" \
  --jq "[.[] | select(.body | startswith(\"$marker\"))][0].id // empty" | head -1)
if [ -n "$cid" ]; then
  gh api -X PATCH "repos/$GITHUB_REPOSITORY/issues/comments/$cid" -f body="$body" >/dev/null
else
  gh api "repos/$GITHUB_REPOSITORY/issues/$pr/comments" -f body="$body" >/dev/null
fi
