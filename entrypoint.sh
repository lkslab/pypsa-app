#!/bin/bash
set -e

# Fix /data ownership for bind mounts created by Docker as root
mkdir -p /data
chown -R appuser:appuser /data

# On a KVM host (compose/compose.sandbox.yaml sets KVM_GID from the host's
# /dev/kvm group), let appuser open the device without running as root:
# join it to a group sharing the host's gid instead of adding capabilities.
if [ -n "${KVM_GID:-}" ] && [ -e /dev/kvm ]; then
  if [ "$KVM_GID" = "0" ]; then
    echo "entrypoint: /dev/kvm is owned by group 0 (root) on the host; refusing" \
      "to add appuser to root rather than run the sandbox as root-privileged." \
      "Fix the host so /dev/kvm belongs to a dedicated group, e.g. the udev" \
      "rule: KERNEL==\"kvm\", GROUP=\"kvm\", MODE=\"0660\"." >&2
    exit 1
  fi
  if ! getent group "$KVM_GID" >/dev/null; then
    groupadd -g "$KVM_GID" hostkvm
  fi
  usermod -aG "$KVM_GID" appuser
fi

# Use tini as PID 1 to clean up zombie processes (e.g. docker health checks)
exec tini -- gosu appuser "$@"
