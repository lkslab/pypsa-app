# syntax=docker/dockerfile:1

# Pinned once, re-declared in every stage that installs pixi, so the app and the
# guest image share one version.
ARG PIXI_VERSION=0.81.0

FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# Stage 1: Frontend stage (builds the SPA the image serves)
FROM node:26-slim@sha256:ec7758ee051e457b468b32bde57b0879010b325bb9862718e9615225ce4aaae1 AS frontend

WORKDIR /app/frontend/app

# Two COPYs so npm ci caches on the lockfile, not on every source edit.
COPY frontend/app/package.json frontend/app/package-lock.json ./
RUN npm ci
COPY frontend/app/ ./
# The chart patch filter imports the backend's allowlist through the @backend-schemas alias.
COPY src/pypsa_app/backend/schemas/echarts_allowlist.json /app/src/pypsa_app/backend/schemas/
# vite.config.ts writes to ../../src/pypsa_app/backend/static/app, so from this
# WORKDIR the build lands at /app/src/pypsa_app/backend/static/app.
RUN npx vite build

# Stage 2: Builder stage
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    git \
    curl \
    libhdf5-dev \
    libnetcdf-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /bin/uv

COPY pyproject.toml uv.lock README.md ./

# The host computes the version from git and injects it, so the build never needs
# .git (which is a pointer file in worktrees anyway). setuptools_scm reads this env
# and uv sync bakes it into the package metadata. Required, so a missing version fails
# loudly here instead of silently shipping a fake one.
ARG SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP
RUN : "${SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP:?required build arg, compute it on the host}" \
    && export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP \
    && uv sync --frozen --extra server --extra policy --no-dev --no-install-project

COPY src/ src/
COPY MANIFEST.in ./

RUN export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP \
    && uv sync --frozen --extra server --extra policy --no-dev

# Stage 3: Runtime stage (pypsa-app backend)
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS backend

ARG PIXI_VERSION

WORKDIR /app

# openssh-client and rsync are the binaries the slurm-ssh compute backend
# (services/runs/compute/slurm_ssh.py, ssh.py) shells out to.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    tini \
    libhdf5-310 \
    libnetcdf22 \
    openssh-client \
    rsync \
    && rm -rf /var/lib/apt/lists/*

# The application runs as appuser from its first process. Docker copies a mount
# point's owner into a fresh named volume only when the path exists in the
# image; an absent path comes up root-owned 0755 and appuser cannot write it.
# So every named-volume target of compose/compose.yaml exists here.
RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser && \
    mkdir -p /data/projects /data/runner /data/store && \
    chown -R appuser:appuser /data

# Copy from builder stage with correct ownership
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv
COPY --from=builder --chown=appuser:appuser /app/src /app/src
COPY --from=frontend --chown=appuser:appuser /app/src/pypsa_app/backend/static/app /app/src/pypsa_app/backend/static/app

# Pixi resolves the conda env of dispatched Snakemake workflows (pypsa-eur et al).
ADD https://pixi.sh/install.sh /pixi-installer.sh
RUN PIXI_VERSION="$PIXI_VERSION" PIXI_NO_PATH_UPDATE=1 PIXI_HOME=/usr/local \
    sh /pixi-installer.sh && rm /pixi-installer.sh

COPY --chown=appuser:appuser alembic.ini ./

# The image must never ship without the SPA or the packaged knowledge base and
# policy registry; fail the build if any is missing.
RUN test -f /app/src/pypsa_app/backend/static/app/index.html \
    && /app/.venv/bin/python -c "import knowledge; assert (knowledge.default_root() / 'general' / 'topics').is_dir(); assert knowledge.registry_root() is not None"

USER appuser

ENV PATH="/app/.venv/bin:$PATH"

# The image always runs the multi-user server stack.
ENV MODE=server

EXPOSE 8000

# tini is PID 1 so the healthcheck's curl children get reaped, under compose
# and plain `docker run` alike.
ENTRYPOINT ["tini", "--"]
CMD ["pypsa-app"]

# Stage 4: Guest stage (guest image for both workflow-run and tool-call microVMs)
#
# Pixi brings the workflow's own Python, so no interpreter, app code or logger
# plugin lives here on the default PATH. Built straight off the Debian release
# `python:3.13-slim` itself is built on (see the `backend` stage), not off
# that image, so no PYTHON_VERSION/PYTHON_SHA256 env or interpreter ever
# reaches the guest through it. The assistant's tool-call jobs get their own
# interpreter from a second, baked pixi env at /opt/tools instead (below),
# kept off this PATH so a dry-run's or a run's own pixi.lock resolution never
# sees it (`runner.vm.mounts.tool_env` is what puts it on PATH, for tool-class
# jobs only).
FROM debian:trixie-slim@sha256:a99cfc517144bc59b1978475ec53b46ecabec7e43635402ee5b77cc54cd1b20a AS guest

ARG PIXI_VERSION

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    git \
    procps \
    && rm -rf /var/lib/apt/lists/*

ADD https://pixi.sh/install.sh /pixi-installer.sh
RUN PIXI_VERSION="$PIXI_VERSION" PIXI_NO_PATH_UPDATE=1 PIXI_HOME=/usr/local \
    sh /pixi-installer.sh && rm /pixi-installer.sh

# The assistant's tool-call jobs' own interpreter and scientific stack,
# resolved once from docker/guest/tools/pixi.lock (pinned to the same
# PIXI_VERSION above) so the build never re-solves. World-readable: the guest
# uid mirrors the host caller (`runner.vm.host.VmHost.create`), never this
# stage's own `appuser`. Pixi's own package cache is cleaned in the same
# layer so it never bloats the image.
COPY docker/guest/tools/ /opt/tools/
RUN pixi install --manifest-path /opt/tools/pixi.toml --locked \
    && chmod -R a+rX /opt/tools \
    && rm -rf /root/.cache/rattler

RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser

USER appuser
WORKDIR /tmp

CMD ["sleep", "infinity"]
