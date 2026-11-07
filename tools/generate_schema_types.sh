#!/usr/bin/env bash
# Regenerate the frontend API types from openapi.json. Pinned to typescript 5.9.3
# because the repo's typescript 7 native preview breaks openapi-typescript. npx runs
# from a scratch dir: newer npm resolves frontend/app/node_modules first, whose
# openapi-typescript is overridden onto typescript 7.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
cd "$scratch"
npx --yes --package typescript@5.9.3 --package openapi-typescript@7.13.0 \
    openapi-typescript "$root/openapi.json" -o "$root/frontend/app/src/lib/api/schema.d.ts"
