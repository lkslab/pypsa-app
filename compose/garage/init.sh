#!/bin/sh
# One-shot setup of the single-node Garage, assign and apply the layout, create
# the bucket, import the fixed key and grant it the bucket. Safe to re-run.
# Runs in the app image (it has curl and no Garage CLI) against the admin API.
set -eu

ADMIN="${GARAGE_ADMIN_URL:-http://garage:3903}"
TOKEN="${GARAGE_ADMIN_TOKEN:?}"
BUCKET="${STORE_BUCKET_NAME:?}"
KEY_ID="${STORE_BUCKET_ACCESS_KEY_ID:?}"
SECRET="${STORE_BUCKET_SECRET_ACCESS_KEY:?}"

call() {
    # method path [body], prints the reply with whitespace removed
    reply=$(curl -fsS -X "$1" -H "Authorization: Bearer $TOKEN" \
        -H "Content-Type: application/json" ${3:+--data "$3"} "$ADMIN$2") || return 1
    printf '%s' "$reply" | tr -d ' \n\r'
}

node=$(call GET /v1/status | sed -n 's/.*"node":"\([0-9a-f]*\)".*/\1/p' | head -n1)
[ -n "$node" ] || { echo "garage-init: no node id" >&2; exit 1; }

if ! call GET /v1/layout | grep -q "\"id\":\"$node\""; then
    call POST /v1/layout "[{\"id\":\"$node\",\"zone\":\"dc1\",\"capacity\":1073741824,\"tags\":[]}]" >/dev/null
    version=$(call GET /v1/layout | sed -n 's/.*"version":\([0-9]*\).*/\1/p' | head -n1)
    call POST /v1/layout/apply "{\"version\":$((version + 1))}" >/dev/null
fi

if ! call GET "/v1/bucket?globalAlias=$BUCKET" >/dev/null 2>&1; then
    call POST /v1/bucket "{\"globalAlias\":\"$BUCKET\"}" >/dev/null
fi
bucket_id=$(call GET "/v1/bucket?globalAlias=$BUCKET" | sed -n 's/^{"id":"\([0-9a-f]*\)".*/\1/p')

call POST /v1/key/import \
    "{\"accessKeyId\":\"$KEY_ID\",\"secretAccessKey\":\"$SECRET\",\"name\":\"pypsa-app\"}" >/dev/null 2>&1 || true
call POST /v1/bucket/allow \
    "{\"bucketId\":\"$bucket_id\",\"accessKeyId\":\"$KEY_ID\",\"permissions\":{\"read\":true,\"write\":true,\"owner\":true}}" >/dev/null
echo "garage-init: bucket $BUCKET ready"
