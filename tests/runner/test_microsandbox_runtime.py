"""The pinned microsandbox wheel's bundled runtime is the one that boots VMs."""

from __future__ import annotations

from pathlib import Path

import microsandbox
import pytest
from microsandbox import RuntimeConfig, resolve_runtime

pytestmark = pytest.mark.kvm


def test_runtime_resolves_to_the_wheels_bundled_msb(tmp_path: Path) -> None:
    """An empty `home` leaves the wheel's bundle as the only runtime, which the
    `kvm` job guarantees by clearing `~/.microsandbox` first."""
    resolved = resolve_runtime(RuntimeConfig(home=str(tmp_path)))

    bundled = Path(microsandbox.__file__).parent / "_bundled"
    assert Path(resolved.msb_path).resolve().is_relative_to(bundled.resolve())
