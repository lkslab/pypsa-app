#!/usr/bin/env bash
# Regenerate the frontend API types from openapi.json. Pinned to typescript 5.9.3
# because the repo's typescript 7 native preview breaks a bare `npx openapi-typescript`.
set -euo pipefail
cd "$(dirname "$0")/../frontend/app"
npx --yes --package typescript@5.9.3 --package openapi-typescript@7.13.0 \
    openapi-typescript ../../openapi.json -o src/lib/api/schema.d.ts
