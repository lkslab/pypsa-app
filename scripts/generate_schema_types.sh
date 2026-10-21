#!/usr/bin/env bash
# Regenerate the frontend API types from openapi.json. Pinned to typescript 5.9.3
# because the repo's typescript 7 native preview breaks a bare `npx openapi-typescript`.
# Runs from the repo root, outside the frontend tree: inside it, npx puts the local
# node_modules/.bin first on PATH, so the local openapi-typescript (and with it the
# local typescript 7) would win over the pinned packages.
set -euo pipefail
cd "$(dirname "$0")/.."
npx --yes --package typescript@5.9.3 --package openapi-typescript@7.13.0 \
    openapi-typescript openapi.json -o frontend/app/src/lib/api/schema.d.ts
