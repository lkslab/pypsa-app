"""`build_surfaces`: the exec host assembles the shell and runtime per runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

from runner.backend import ShellBackend
from runner.exechost.app import build_surfaces
from runner.exechost.settings import ExecHostSettings
from runner.percall.runtime import ProcessRuntime
from runner.percall.vm import MicroVMRuntime
from runner.transports.microvm import MicroVMTransport
from runner.transports.process import ProcessTransport
from runner.vmlifecycle import VmCap

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

SECRET = "s3cret-s3cret-s3cret"


def _settings(
    runtime: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> ExecHostSettings:
    monkeypatch.setenv("EXEC_RUNTIME", runtime)
    return ExecHostSettings(secret=SECRET, projects_root=str(root), max_vms=3)


def test_microvm_shares_one_cap_between_transport_and_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/x/runner:1")
    monkeypatch.setenv("VM_PIXI_DIR", str(tmp_path / "pixi"))
    shell, runtime = build_surfaces(_settings("microvm", tmp_path, monkeypatch))

    assert isinstance(shell, ShellBackend)
    assert isinstance(runtime, MicroVMRuntime)
    transport = shell._transport
    assert isinstance(transport, MicroVMTransport)
    assert isinstance(runtime.cap, VmCap)
    assert transport._cap is runtime.cap
    assert transport._vm is runtime.vm
    assert runtime.cap.max_vms == 3


def test_unsafe_process_builds_a_process_backend_and_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell, runtime = build_surfaces(_settings("unsafe-process", tmp_path, monkeypatch))

    assert isinstance(shell, ShellBackend)
    assert isinstance(shell._transport, ProcessTransport)
    assert isinstance(runtime, ProcessRuntime)
