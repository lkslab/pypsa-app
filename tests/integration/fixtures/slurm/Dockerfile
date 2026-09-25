# syntax=docker/dockerfile:1

# Single-node Slurm cluster fixture: slurmctld, slurmd, slurmdbd, mariadb and
# sshd all in one container, hostname "slurm", exercised by the slurm-ssh
# compute backend's integration tests. Not a production image; never shipped.
FROM ubuntu:24.04@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3

ARG PIXI_VERSION=0.69.0

# slurmdbd/mariadb-server: snakemake-executor-plugin-slurm polls job status
# exclusively via `sacct`, which needs a real accounting storage backend
# (see slurmdbd.conf and slurm.conf's AccountingStorageType).
RUN apt-get update && apt-get install -y --no-install-recommends \
    slurmctld \
    slurmd \
    slurm-client \
    slurmdbd \
    mariadb-server \
    munge \
    openssh-server \
    rsync \
    git \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Same pixi pin as the root Dockerfile's runner stage: the slurm-ssh backend
# resolves a workflow's conda env with it on the remote side too.
ADD https://pixi.sh/install.sh /pixi-installer.sh
RUN PIXI_VERSION="$PIXI_VERSION" PIXI_NO_PATH_UPDATE=1 PIXI_HOME=/usr/local \
    sh /pixi-installer.sh && rm /pixi-installer.sh

# useradd locks the password field (`!`) by default and sshd refuses even
# pubkey logins for a locked account (UsePAM is off here, so this is sshd's
# own check, not PAM's). `*` unlocks it without any matchable hash, so no
# password path opens regardless of PAM's nullok.
RUN useradd -m -s /bin/bash hpc && usermod -p '*' hpc

COPY slurm.conf /etc/slurm/slurm.conf
COPY cgroup.conf /etc/slurm/cgroup.conf
COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# slurmdbd's own permission check wants this file owned by the user it runs as
# (SlurmUser=slurm above) and mode 600, since it carries StoragePass.
COPY --chown=slurm:slurm slurmdbd.conf /etc/slurm/slurmdbd.conf
RUN chmod 600 /etc/slurm/slurmdbd.conf

# StateSaveLocation and SlurmdSpoolDir from slurm.conf. /var/log/slurm is
# slurm:slurm so slurmdbd (which runs as that user) can write its LogFile
# there too; slurmctld/slurmd run as root by default and can write it either way.
RUN mkdir -p /var/spool/slurmctld /var/spool/slurmd /var/log/slurm \
    && chown slurm:slurm /var/log/slurm

EXPOSE 22

ENTRYPOINT ["/entrypoint.sh"]
