"""Pure host checks for the microVM runtime: KVM device access and kernel floor.

No I/O beyond a stat and an access() check, and no imports of microsandbox, so
these run unconditionally in the unit suite regardless of whether the host has
KVM or the sandbox extra installed.
"""

import os
from pathlib import Path

# The microvm runtime needs kernel-level virtio-vsock and pidfd support that
# only lands at 5.6; RuntimeUnavailableError names this floor when a host
# fails the check.
KERNEL_FLOOR = (5, 6)


def kvm_available(device: Path = Path("/dev/kvm")) -> bool:
    """True when the KVM device node exists and this process can read and write it."""
    return device.exists() and os.access(device, os.R_OK | os.W_OK)


def kernel_version(release: str | None = None) -> tuple[int, int]:
    """Parse `(major, minor)` from a uname release string, e.g. "5.6.0-arch1"."""
    text = release if release is not None else os.uname().release
    major, minor = text.split(".")[:2]
    return int(major), int(minor)
