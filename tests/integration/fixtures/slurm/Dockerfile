# syntax=docker/dockerfile:1

# Single-node Slurm cluster fixture: slurmctld, slurmd and sshd all in one
# container, hostname "slurm", exercised by the slurm-ssh compute backend's
# integration tests. Not a production image; never shipped.
FROM ubuntu:24.04

ARG PIXI_VERSION=0.69.0

RUN apt-get update && apt-get install -y --no-install-recommends \
    slurmctld \
    slurmd \
    slurm-client \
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

# useradd locks the password field by default; PAM's account check refuses
# even pubkey logins for a locked account, so clear it (PasswordAuthentication
# stays off in sshd_config, so this opens no password login).
RUN useradd -m -s /bin/bash hpc && passwd -d hpc

COPY slurm.conf /etc/slurm/slurm.conf
COPY cgroup.conf /etc/slurm/cgroup.conf
COPY sshd_config /etc/ssh/sshd_config
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# StateSaveLocation and SlurmdSpoolDir from slurm.conf: created here so
# ownership is deterministic instead of relying on package defaults.
RUN mkdir -p /var/spool/slurmctld /var/spool/slurmd /var/log/slurm \
    && chown slurm:slurm /var/spool/slurmctld /var/log/slurm

EXPOSE 22

ENTRYPOINT ["/entrypoint.sh"]
