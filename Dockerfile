# syntax=docker/dockerfile:1

# Stage 1: Frontend stage (builds the SPA the image serves)
FROM node:26-slim@sha256:14bf3eac4bf209d906d3c41256597d3ab1f926b2e93a79e9bdfe1efd32454239 AS frontend

WORKDIR /app/frontend/app

# Two COPYs so npm ci caches on the lockfile, not on every source edit.
COPY frontend/app/package.json frontend/app/package-lock.json ./
RUN npm ci
COPY frontend/app/ ./
# vite.config.ts writes to ../../src/pypsa_app/backend/static/app, so from this
# WORKDIR the build lands at /app/src/pypsa_app/backend/static/app.
RUN npx vite build

# Stage 2: Builder stage
FROM python:3.14-slim@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    git \
    curl \
    libhdf5-dev \
    libnetcdf-dev \
    && rm -rf /var/lib/apt/lists/*

ADD https://astral.sh/uv/install.sh /uv-installer.sh
RUN sh /uv-installer.sh && rm /uv-installer.sh

ENV PATH="/root/.local/bin:$PATH"

COPY pyproject.toml uv.lock README.md ./

# The host computes the version from git and injects it, so the build never needs
# .git (which is a pointer file in worktrees anyway). setuptools_scm reads this env
# and uv sync bakes it into the package metadata. Required, so a missing version fails
# loudly here instead of silently shipping a fake one.
ARG SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP
RUN : "${SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP:?required build arg, compute it on the host}" \
    && export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP \
    && uv sync --frozen --extra server --extra sandbox --no-dev --no-install-project

COPY src/ src/
COPY MANIFEST.in ./

RUN export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP \
    && uv sync --frozen --extra server --extra sandbox --no-dev

# Stage 3: Runtime stage (pypsa-app backend)
FROM python:3.14-slim@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS backend

WORKDIR /app

# Install minimal runtime libraries
RUN apt-get update && apt-get install -y \
    curl \
    git \
    gosu \
    tini \
    libhdf5-310 \
    libnetcdf22 \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user for running the application
RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser && \
    mkdir -p /data/networks && \
    chown -R appuser:appuser /data

# Copy from builder stage with correct ownership
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv
COPY --from=builder --chown=appuser:appuser /app/src /app/src
COPY --from=frontend --chown=appuser:appuser /app/src/pypsa_app/backend/static/app /app/src/pypsa_app/backend/static/app

# Pixi resolves the conda env of dispatched Snakemake workflows (pypsa-eur et al).
ADD https://pixi.sh/install.sh /pixi-installer.sh
RUN PIXI_NO_PATH_UPDATE=1 PIXI_HOME=/usr/local sh /pixi-installer.sh && rm /pixi-installer.sh

COPY --chown=appuser:appuser alembic.ini ./
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# The image must never ship without the SPA or the assistant's knowledge base
# (the submodule under src/pypsa_app/knowledge); fail the build if either is missing.
RUN test -f /app/src/pypsa_app/backend/static/app/index.html \
    && test -d /app/src/pypsa_app/knowledge/cookbooks

ENV PATH="/app/.venv/bin:$PATH"

# The image always runs the multi-user server stack.
ENV MODE=server

EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["pypsa-app"]

# Stage 4: Sandbox stage (the agent's per-tool-call microVM image)
#
# Deliberately minimal: no pixi, no conda solver, no app code. Only the
# scientific stack the agent's tools import at runtime, installed with plain
# pip from a pinned top-level requirements file (docker/sandbox/requirements.txt).
FROM python:3.14-slim@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS sandbox

COPY docker/sandbox/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser

USER appuser
WORKDIR /tmp

CMD ["sleep", "infinity"]


# Stage 5: Runner stage (prototype guest image for workflow-run microVMs)
#
# What a Snakemake run needs and nothing else: pixi (which brings the
# workflow's own Python from pixi.lock, so this stage deliberately has no
# interpreter of its own), git, bash, CA certificates and procps so the spike
# can read the guest's process tree. No app code, no solver, no logger plugin:
# the launch path deploys the plugin per run into the control directory. Same
# base digest as `sandbox` so the two tarballs share layers; that, not the
# interpreter, is why this is python:3.14-slim rather than a bare Debian.
FROM python:3.14-slim@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS runner

ARG PIXI_VERSION=0.69.0

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    git \
    procps \
    && rm -rf /var/lib/apt/lists/*

# The base image ships python3; drop it so a guest cannot mistake it for the
# workflow's interpreter and so the runtime surface stays what pixi brings.
RUN apt-get purge -y python3 python3-minimal libpython3-stdlib 2>/dev/null; \
    rm -rf /usr/local/bin/python* /usr/local/lib/python* /usr/local/bin/pip* \
    && ! command -v python3

ADD https://pixi.sh/install.sh /pixi-installer.sh
RUN PIXI_VERSION="$PIXI_VERSION" PIXI_NO_PATH_UPDATE=1 PIXI_HOME=/usr/local \
    sh /pixi-installer.sh && rm /pixi-installer.sh

RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser

USER appuser
WORKDIR /tmp

CMD ["sleep", "infinity"]
