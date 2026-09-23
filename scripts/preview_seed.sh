#!/usr/bin/env bash
# Seed a freshly deployed preview: one "seed" project with a workspace pinned to
# the deployment's default workflow (real pypsa-eur on dev/previews) and two
# bundled example networks (eur-validation-run, scigrid-de) for reviewers to
# browse. Runless by design: it never submits a solve, so a reseed is fast and
# cannot hinge on a solver succeeding. The examples ship in seed-networks/ so
# seeding never depends on an external download.
# Idempotent, a stack that already holds the seed project is left alone.
# Run from the deployed checkout root. Usage: preview_seed.sh <base-url>
#   <base-url>  app root, e.g. https://pr-7.dev.pypsa.org (a bare port is
#               treated as http://127.0.0.1:<port> for local runs).
set -euo pipefail

BASE=${1:?usage: preview_seed.sh <base-url>}
[[ "$BASE" =~ ^[0-9]+$ ]] && BASE="http://127.0.0.1:$BASE"
API="${BASE%/}/api/v1"
JAR=$(mktemp)
trap 'rm -f "$JAR"' EXIT

# Bundled example networks live next to this script in the checkout.
SEED_NETWORKS="$(cd "$(dirname "${BASH_SOURCE[0]}")/seed-networks" && pwd)"

# Pin the app host to a specific IP (local traefik) when seeding from behind the
# ingress, so calls skip the Cloudflare edge and its IP allowlist. Set
# PREVIEW_RESOLVE=127.0.0.1 on the VM; unset for a direct local run.
RESOLVE_OPT=()
if [[ -n "${PREVIEW_RESOLVE:-}" ]]; then
  host=${BASE#*://}; host=${host%%/*}; host=${host%%:*}
  RESOLVE_OPT=(--resolve "$host:443:$PREVIEW_RESOLVE")
fi

api() {  # api <method> <path> [curl args...]
  local method=$1 path=$2
  shift 2
  curl -sL --max-time 60 "${RESOLVE_OPT[@]}" -b "$JAR" -c "$JAR" -X "$method" "$API$path" "$@"
}
field() { python3 -c "import json,sys; print(json.load(sys.stdin)[\"$1\"])"; }

# Provision the first admin the seed then logs in as. Nothing else creates it,
# so a fresh stack sits on the setup page until this runs. 409 (already set up)
# is expected on a warm stack; curl exits 0 on it, so it does not abort the seed.
api POST /auth/setup -H 'Content-Type: application/json' \
  -d '{"username":"dev","email":"dev@pypsa.org","password":"dev-preview-pw"}' -o /dev/null

api POST /auth/login -H 'Content-Type: application/json' \
  -d '{"identifier":"dev","password":"dev-preview-pw"}' -o /dev/null

# Look for the seed project specifically: a fresh admin already owns an
# auto-created personal project, so a bare project count is never zero.
if [[ $(api GET "/projects/" | python3 -c 'import json,sys; print(sum(1 for p in json.load(sys.stdin)["data"] if p["name"] == "seed"))') -gt 0 ]]; then
  echo "already seeded"
  exit 0
fi

pid=$(api POST /projects/ -H 'Content-Type: application/json' -d '{"name":"seed"}' | field id)

# Pin a workspace so the seed project is ready to run interactively. Omit the
# workflow so the deployment default applies (real pypsa-eur on dev/previews,
# the fixture on a bare test stack) rather than hardcoding a URL here. Creation
# queues a background clone; a real pypsa-eur clone is the one slow step, so the
# poll window is generous. No run is submitted.
api POST "/projects/$pid/workspace" -H 'Content-Type: application/json' -d '{}' -o /dev/null
wsstatus=""
for _ in $(seq 1 90); do
  wsstatus=$(api GET "/projects/$pid/workspace" | field status)
  [[ "$wsstatus" == ready ]] && break
  sleep 2
done
[[ "$wsstatus" == ready ]] || { echo "seed workspace stuck in $wsstatus" >&2; exit 1; }

# Two realistic example networks for reviewers to browse: a pypsa-eur validation
# run and a solved SciGRID model of the German grid. Both ship in the checkout,
# so seeding never depends on an external download.
api POST /networks/ -F "file=@$SEED_NETWORKS/eur-validation-run.nc;filename=eur-validation-run.nc" -F "project_id=$pid" -o /dev/null
api POST /networks/ -F "file=@$SEED_NETWORKS/scigrid-de.nc;filename=scigrid-de.nc" -F "project_id=$pid" -o /dev/null

# The imports are queued tasks. Confirm both landed before calling it good.
for _ in $(seq 1 24); do
  [[ $(api GET "/networks/?project_id=$pid" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))') -ge 2 ]] && { echo "seeded project, workspace, and two example networks"; exit 0; }
  sleep 5
done
echo "network imports did not all land" >&2
exit 1
