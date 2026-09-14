"""Pure KVM device and kernel version checks."""

import stat
from pathlib import Path

from agent.hostcheck import KERNEL_FLOOR, kernel_version, kvm_available


def test_kvm_unavailable_for_missing_device(tmp_path: Path) -> None:
    assert kvm_available(tmp_path / "no-such-device") is False


def test_kvm_available_for_readable_writable_file(tmp_path: Path) -> None:
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert kvm_available(device) is True


def test_kernel_version_parses_major_minor() -> None:
    assert kernel_version("5.6.0-arch1") == (5, 6)


def test_kernel_version_below_floor_is_detected() -> None:
    assert kernel_version("4.19.0") < KERNEL_FLOOR
