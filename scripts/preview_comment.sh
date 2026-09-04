#!/usr/bin/env bash
# Upsert the one sticky preview comment on a PR. The body comes from stdin
# and the marker line is prepended here. Needs GH_TOKEN and GITHUB_REPOSITORY.
# Usage: preview_comment.sh <pr-number> <<< "body markdown"
# Uses the REST API via curl (no gh dependency; the VM reconciler has no gh).
set -euo pipefail

pr=${1:?usage: preview_comment.sh <pr-number>}
: "${GH_TOKEN:?}" "${GITHUB_REPOSITORY:?}"
marker="<!-- preview-url -->"
# The marker needs its own line and a blank line after it. A leading HTML
# comment opens an HTML block and GitHub stops rendering markdown there.
body="$marker

$(cat)"

api="https://api.github.com/repos/$GITHUB_REPOSITORY"
auth=(-H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json")

# Only upsert a comment this token authored; editing another author's comment
# (e.g. a legacy github-actions[bot] one) is a 403, so post a fresh one instead.
me=$(curl -sfL "${auth[@]}" "https://api.github.com/user" | python3 -c 'import json,sys; print(json.load(sys.stdin)["login"])')
cid=$(curl -sfL "${auth[@]}" "$api/issues/$pr/comments?per_page=100" \
  | MARKER="$marker" ME="$me" python3 -c 'import json,os,sys
m=os.environ["MARKER"]; me=os.environ["ME"]
print(next((str(c["id"]) for c in json.load(sys.stdin)
            if c["body"].startswith(m) and c["user"]["login"]==me), ""))')

payload=$(python3 -c 'import json,sys; print(json.dumps({"body": sys.stdin.read()}))' <<<"$body")
if [ -n "$cid" ]; then
  curl -sf -X PATCH "${auth[@]}" "$api/issues/comments/$cid" -d "$payload" >/dev/null
else
  curl -sf -X POST "${auth[@]}" "$api/issues/$pr/comments" -d "$payload" >/dev/null
fi
