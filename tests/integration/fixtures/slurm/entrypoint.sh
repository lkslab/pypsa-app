#!/bin/bash
# Boots the single-node fixture cluster: munge, mariadb, slurmdbd, slurmctld,
# slurmd, then sshd as the foreground process. Runs as root; sshd and slurmd
# both need it to switch to the calling/job user.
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

# The mariadb-server package already runs mariadb-install-db as part of its
# own postinst, so /var/lib/mysql carries an initialized data directory baked
# into the image layer itself; there is no separate volume, so every container
# boots from that exact same layer, and there is nothing left to initialize
# here beyond the runtime socket directory (/run is never persisted).
mkdir -p /run/mysqld
chown mysql:mysql /run/mysqld
runuser -u mysql -- /usr/sbin/mariadbd --datadir=/var/lib/mysql &
for i in $(seq 1 30); do
  mysqladmin ping >/dev/null 2>&1 && break
  sleep 1
done
mysql -u root <<'SQL'
CREATE DATABASE IF NOT EXISTS slurm_acct_db;
CREATE USER IF NOT EXISTS 'slurm'@'localhost' IDENTIFIED BY 'slurm-fixture';
GRANT ALL ON slurm_acct_db.* TO 'slurm'@'localhost';
SQL

# slurmdbd.conf sets SlurmUser=slurm; slurmdbd reads the config as root (it
# needs the 600 permissions check to pass, see the Dockerfile) then drops to
# that user for the rest of its life, same shape as slurmctld/slurmd below.
/usr/sbin/slurmdbd

# snakemake-executor-plugin-slurm's only status source is `sacct`, which needs
# the fixture cluster registered in slurmdbd's association database; there is
# no separate readiness probe for slurmdbd in this Slurm version (sacctmgr has
# no `ping`), so retrying the registration call is also the wait for it to be
# up. A second boot (or a retry after a transient failure) hits "already
# exists" instead of "Adding Cluster", which is just as good a sign it is up.
for i in $(seq 1 30); do
  if sacctmgr -i add cluster slurm-fixture 2>&1 | grep -qE "Adding Cluster|already exists"; then
    break
  fi
  sleep 1
done
# The sinfo-based compose healthcheck cannot see slurmdbd at all, so a
# registration that never lands here would otherwise go green anyway and
# only surface minutes later as sacct returning nothing and both slurm tests
# timing out. Failing the boot puts the cause in `docker compose logs slurm`.
# -P (parsable) because the default table truncates ClusterName to ten
# characters ("slurm-fix+"), which a fixed-string match can never hit.
sacctmgr -nP list cluster slurm-fixture format=cluster | grep -qx slurm-fixture \
  || { echo "slurmdbd never accepted the slurm-fixture cluster registration" >&2; exit 1; }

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

# The hub's store host is its BASE_URL host, `localhost:<port>` on this stack,
# and the site step speaks plain http only to a loopback host. Forward that
# port to the api service so the cluster reaches the hub the way a host-side
# client does. Garage needs no forward: its presigned URLs name `garage`.
socat "TCP-LISTEN:${APP_PORT:-8000},bind=127.0.0.1,fork,reuseaddr" TCP:api:8000 &

exec /usr/sbin/sshd -D -e
