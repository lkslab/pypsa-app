#!/bin/bash
set -e

# Fix /data ownership for bind mounts created by Docker as root
mkdir -p /data
chown -R appuser:appuser /data

# On a KVM host (compose/compose.sandbox.yaml sets KVM_GID from the host's
# /dev/kvm group), let appuser open the device without running as root:
# join it to a group sharing the host's gid instead of adding capabilities.
if [ -n "${KVM_GID:-}" ] && [ -e /dev/kvm ]; then
  if ! getent group "$KVM_GID" >/dev/null; then
    groupadd -g "$KVM_GID" hostkvm
  fi
  usermod -aG "$KVM_GID" appuser
fi

# Use tini as PID 1 to clean up zombie processes (e.g. docker health checks)
exec tini -- gosu appuser "$@"
