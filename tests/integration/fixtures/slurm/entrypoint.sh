#!/bin/bash
# Boots the single-node fixture cluster: munge, slurmctld, slurmd, then sshd
# as the foreground process. Runs as root; sshd and slurmd both need it to
# switch to the calling/job user.
#
# slurmd initializes a cgroup context unconditionally (independent of
# ProctrackType/TaskPlugin), so the container needs a writable, private cgroup
# v2 view: the compose service running this image needs `privileged: true`.
# A bind mount of the host's real /sys/fs/cgroup is deliberately not an
# option even with cap_add SYS_ADMIN: cgroup2 stays read-only that way for an
# unprivileged container, and forcing it writable would let slurmd create and
# tear down scopes in the host's own systemd tree instead of a private one.
set -e

# Bind-mounted files carry host ownership and permissions that fail sshd's
# StrictModes and Slurm's/munge's own perm checks, so copy them into place
# with the owner and mode each daemon demands instead of using them in place.
install -o root -g root -m 600 /run/slurm-fixture/ssh_host_ed25519_key /etc/ssh/ssh_host_ed25519_key
install -o root -g root -m 644 /run/slurm-fixture/ssh_host_ed25519_key.pub /etc/ssh/ssh_host_ed25519_key.pub

mkdir -p /home/hpc/.ssh
install -o hpc -g hpc -m 600 /run/slurm-fixture/id_ed25519.pub /home/hpc/.ssh/authorized_keys
chown hpc:hpc /home/hpc/.ssh
chmod 700 /home/hpc/.ssh

# The munge package generates /etc/munge/munge.key at install; the guard
# only covers an image or mount without one, since slurmctld/slurmd refuse
# to start without a working munge socket.
if [ ! -f /etc/munge/munge.key ]; then
  /usr/sbin/mungekey --create
fi
chown munge:munge /etc/munge/munge.key
chmod 400 /etc/munge/munge.key
mkdir -p /run/munge
chown munge:munge /run/munge
runuser -u munge -- /usr/sbin/munged

mkdir -p /scratch/pypsa-app /var/cache/pixi
chown hpc:hpc /scratch/pypsa-app /var/cache/pixi

# The cgroup/v2 plugin (mandatory for slurmd regardless of ProctrackType or
# TaskPlugin) mkdirs its job-step scope non-recursively, so the parent needs
# to exist up front on a container's fresh, otherwise-empty private cgroup
# root (no systemd here to have created it).
mkdir -p /sys/fs/cgroup/system.slice

/usr/sbin/slurmctld
/usr/sbin/slurmd

# sshd's privilege-separation directory; the openssh-server package normally
# creates it from a tmpfiles.d rule that a container's init never runs.
mkdir -p /run/sshd

exec /usr/sbin/sshd -D -e
