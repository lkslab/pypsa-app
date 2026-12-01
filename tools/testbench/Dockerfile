# syntax=docker/dockerfile:1
# Build with `docker build -t testbench tools/testbench`, since the root .dockerignore excludes tools/.

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

# Stage 1: console SPA, also the node toolchain the final image copies for PR worktree builds.
FROM node:26-slim@sha256:ec7758ee051e457b468b32bde57b0879010b325bb9862718e9615225ce4aaae1 AS frontend

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# vite.config.ts writes to ../testbench/static, which lands at /build/testbench/static from this WORKDIR.
RUN npx vite build

# Stage 2: console runtime
FROM python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc

# git fetches PR heads, and gcc, g++ and the -dev libs build the app's native dependencies on uv sync in a worktree.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    git \
    libhdf5-dev \
    libnetcdf-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /bin/
# node, npm and npx for `npm ci` and `npx vite build` in a worktree's frontend/app.
COPY --from=frontend /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY testbench/ testbench/
COPY --from=frontend /build/testbench/static testbench/static
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH" \
    TESTBENCH_DATA_DIR=/data \
    TESTBENCH_RESULTS_DIR=/data/results \
    TESTBENCH_HOST=0.0.0.0

VOLUME /data
EXPOSE 4318

CMD ["testbench", "serve"]
