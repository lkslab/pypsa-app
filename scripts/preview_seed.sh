#!/usr/bin/env bash
# Seed a freshly deployed preview with the e2e data surface: the fixture
# network, one project, and one minimal snakemake run against the fixture
# workflow served by the gitserver. Idempotent, skips whatever already exists.
# Run from the deployed checkout root. Usage: preview_seed.sh <port>
set -euo pipefail

PORT=${1:?usage: preview_seed.sh <port>}
API="http://127.0.0.1:$PORT/api/v1"
JAR=$(mktemp)
trap 'rm -f "$JAR"' EXIT

api() {  # api <method> <path> [curl args...]
  local method=$1 path=$2
  shift 2
  curl -sL --max-time 60 -b "$JAR" -c "$JAR" -X "$method" "$API$path" "$@"
}

count() { python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))'; }

api POST /auth/login -H 'Content-Type: application/json' \
  -d '{"identifier":"dev","password":"dev-preview-pw"}' -o /dev/null

if [[ $(api GET "/networks/" | count) -eq 0 ]]; then
  api POST /networks/ -F "file=@e2e/fixtures/network.nc" -o /dev/null
  echo "seeded fixture network"
fi

if [[ $(api GET "/projects/" | count) -eq 0 ]]; then
  pid=$(api POST /projects/ -H 'Content-Type: application/json' -d '{"name":"seed"}' \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  # Fire and forget. The run completes in the background (the first run on a
  # cold stack pays the pixi/conda solve, minutes not seconds).
  api POST /runs/ -H 'Content-Type: application/json' \
    -d "{\"project_id\":\"$pid\",\"workflow\":\"http://gitserver/workflow.git\",\"configfile\":\"config/config.yaml\"}" -o /dev/null
  echo "seeded project + fixture run"
fi
