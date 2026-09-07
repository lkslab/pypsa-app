#!/usr/bin/env bash
# Seed a freshly deployed preview: one project plus one snakemake run of the
# fixture workflow's network target, then import the run's network output.
# The app's network therefore comes from a real run with real logs.
# Idempotent, a stack that already has a project is left alone.
# Run from the deployed checkout root. Usage: preview_seed.sh <base-url>
#   <base-url>  app root, e.g. https://pr-7.dev.pypsa.org (a bare port is
#               treated as http://127.0.0.1:<port> for local runs).
set -euo pipefail

BASE=${1:?usage: preview_seed.sh <base-url>}
[[ "$BASE" =~ ^[0-9]+$ ]] && BASE="http://127.0.0.1:$BASE"
API="${BASE%/}/api/v1"
JAR=$(mktemp)
NC=$(mktemp)
trap 'rm -f "$JAR" "$NC"' EXIT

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

if [[ $(api GET "/projects/" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))') -gt 0 ]]; then
  echo "already seeded"
  exit 0
fi

pid=$(api POST /projects/ -H 'Content-Type: application/json' -d '{"name":"seed"}' | field id)

# A project needs a materialized workspace before its first run: it pins the
# workflow the run used to carry inline. Creation queues a background clone, so
# poll the workspace until it is ready before submitting the run.
api POST "/projects/$pid/workspace" -H 'Content-Type: application/json' \
  -d '{"workflow":"http://gitserver/workflow.git"}' -o /dev/null
wsstatus=""
for _ in $(seq 1 30); do
  wsstatus=$(api GET "/projects/$pid/workspace" | field status)
  [[ "$wsstatus" == ready ]] && break
  sleep 2
done
[[ "$wsstatus" == ready ]] || { echo "seed workspace stuck in $wsstatus" >&2; exit 1; }

rid=$(api POST /runs/ -H 'Content-Type: application/json' \
  -d "{\"project_id\":\"$pid\",\"configfile\":\"config/network.yaml\"}" | field id)

# The workflow has no dependencies, so the run finishes in seconds.
status=PENDING
for _ in $(seq 1 60); do
  status=$(api GET "/runs/$rid" | field status)
  case "$status" in
    COMPLETED) break ;;
    FAILED|ERROR|CANCELLED|CRASHED) echo "seed run ended $status" >&2; exit 1 ;;
  esac
  sleep 5
done
[[ "$status" == COMPLETED ]] || { echo "seed run stuck in $status" >&2; exit 1; }

# The workdir is the workflow checkout, so the run's output lists under
# results/ with no prefix.
ncpath=$(api GET "/projects/$pid/workdir?path=results" | python3 -c '
import json, sys
print(next(e["path"] for e in json.load(sys.stdin)["entries"] if e["path"].endswith("results/network.nc")))')
dl=$(api GET "/runs/$rid/outputs/$ncpath" -o "$NC" -w "%{http_code}")
[[ "$dl" == 200 ]] || { echo "network download returned $dl" >&2; exit 1; }
api POST /networks/ -F "file=@$NC;filename=network.nc" -o /dev/null

# A realistic pypsa-eur network for reviewers to browse. Cached on the mbp
# devbox once (survives the per-stack rsync --delete); delete the file to refresh.
EUR="$HOME/dev/previews/eur-validation-run.nc"
if [[ ! -s "$EUR" ]]; then
  mkdir -p "$(dirname "$EUR")"
  curl -sfL --max-time 120 -u "PWwyPZL3nGQ2q9n:" \
    "https://tubcloud.tu-berlin.de/public.php/webdav/eur-validation-run.nc" -o "$EUR.tmp" \
    && mv "$EUR.tmp" "$EUR" || { rm -f "$EUR.tmp"; echo "eur validation network download failed, skipping" >&2; }
fi
[[ -s "$EUR" ]] && api POST /networks/ -F "file=@$EUR;filename=eur-validation-run.nc" -o /dev/null

# The import is a queued task. Confirm it landed before calling the seed good.
for _ in $(seq 1 12); do
  [[ $(api GET "/networks/" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))') -gt 0 ]] && { echo "seeded project, run, and its network output"; exit 0; }
  sleep 5
done
echo "network import did not land" >&2
exit 1
