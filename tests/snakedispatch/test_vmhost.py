"""Pure KVM device, kernel version and host resource checks."""

import stat
from pathlib import Path

import pytest

from snakedispatch.vmhost import (
    KERNEL_FLOOR,
    VmHostError,
    check_vm_host,
    host_memory_mib,
    kernel_version,
    kvm_available,
)


def test_kvm_unavailable_for_missing_device(tmp_path: Path) -> None:
    assert kvm_available(tmp_path / "no-such-device") is False


def test_kvm_unavailable_for_a_path_that_cannot_be_opened_read_write(
    tmp_path: Path,
) -> None:
    """`os.access` can pass where a real open() is refused, so `kvm_available`
    must also attempt a real read-write open, not stop at `os.access`."""
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR)  # read-only: os.access(R_OK|W_OK) already fails

    assert kvm_available(device) is False


def test_kvm_available_for_readable_writable_file(tmp_path: Path) -> None:
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert kvm_available(device) is True


def test_kernel_version_parses_major_minor() -> None:
    assert kernel_version("5.6.0-arch1") == (5, 6)


def test_kernel_version_below_floor_is_detected() -> None:
    assert kernel_version("4.19.0") < KERNEL_FLOOR


def test_check_vm_host_raises_kvm_message_for_missing_device(tmp_path: Path) -> None:
    with pytest.raises(
        VmHostError, match=r"^KVM device .* is missing or not accessible$"
    ):
        check_vm_host(tmp_path / "no-such-device")


def test_check_vm_host_raises_kernel_message_for_old_kernel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR | stat.S_IWUSR)
    monkeypatch.setattr(
        "snakedispatch.vmhost.kernel_version", lambda: kernel_version("5.4.0")
    )

    with pytest.raises(VmHostError, match=r"^kernel 5\.4 is older than 5\.6$"):
        check_vm_host(device)


def test_host_memory_mib_parses_mem_total_from_meminfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = "MemTotal:       65536000 kB\nMemFree:         1234000 kB\n"
    monkeypatch.setattr("snakedispatch.vmhost._read_meminfo", lambda: fixture)

    assert host_memory_mib() == 64000
