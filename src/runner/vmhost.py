"""Pure host facts for the microVM runtime, KVM device access, kernel floor,
CPU count and memory.

No microsandbox import here, so these run unconditionally in the unit suite
regardless of whether the host has KVM or the `microvm` extra installed.
Shared by the agent's tool-call VM runtime and runner's microVM
transport (`transports/microvm.py`), both of which refuse to start when
`check_vm_host` raises.
"""

import os
from pathlib import Path

# The microvm runtime needs kernel-level virtio-vsock and pidfd support that
# only lands at 5.6. check_vm_host names this floor when a host fails it.
KERNEL_FLOOR = (5, 6)

_MEMINFO_PATH = Path("/proc/meminfo")


class VmHostError(RuntimeError):
    """This host cannot run a microVM. The message names which check failed."""


class VmImageError(RuntimeError):
    """The configured guest image could not be resolved or booted. The
    message names the setting and the SDK failure."""


def kvm_available(device: Path = Path("/dev/kvm")) -> bool:
    """True when the KVM device node exists, this process can read and write
    it per `os.access`, and a real read-write open of it also succeeds.

    `os.access` alone is not enough. It can report a path as read-write
    accessible where a real `open()` is still refused, so this also performs
    (and immediately closes) a real open.
    """
    if not device.exists() or not os.access(device, os.R_OK | os.W_OK):
        return False
    try:
        fd = os.open(device, os.O_RDWR)
    except OSError:
        return False
    os.close(fd)
    return True


def kernel_version(release: str | None = None) -> tuple[int, int]:
    """Parse `(major, minor)` from a uname release string, e.g. "5.6.0-arch1"."""
    text = release if release is not None else os.uname().release
    major, minor = text.split(".")[:2]
    return int(major), int(minor)


def host_cpu_count() -> int:
    """The number of CPUs this process may use, per its scheduler affinity mask."""
    return len(os.sched_getaffinity(0))


def _read_meminfo() -> str:
    return _MEMINFO_PATH.read_text()


def host_memory_mib() -> int:
    """Host `MemTotal` from `/proc/meminfo`, floored from kiB to MiB."""
    for line in _read_meminfo().splitlines():
        if line.startswith("MemTotal:"):
            kib = int(line.split()[1])
            return kib // 1024
    msg = "MemTotal not found in /proc/meminfo"
    raise VmHostError(msg)


def check_vm_host(device: Path = Path("/dev/kvm")) -> None:
    """Raise `VmHostError` naming the first failing check, KVM device access
    then the kernel floor.

    Callers translate this into their own vocabulary. The agent re-raises it
    as `RuntimeUnavailableError`, runner as its own boot refusal.
    """
    if not kvm_available(device):
        msg = f"KVM device {device} is missing or not accessible"
        raise VmHostError(msg)

    major, minor = kernel_version()
    if (major, minor) < KERNEL_FLOOR:
        floor_major, floor_minor = KERNEL_FLOOR
        msg = f"kernel {major}.{minor} is older than {floor_major}.{floor_minor}"
        raise VmHostError(msg)
