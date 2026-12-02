"""`Vm` and `VmExec`, the handles `VmHost` hands out.

A created `Vm` owns its `VmCap` slot and shadow scratch root, released by
`destroy` (the slot also by `detach`). A `Vm` from `VmHost.get` or
`VmHost.attached` holds neither and cannot exec, since the SDK's
`SandboxHandle` has no exec, fs or detach.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import TYPE_CHECKING, cast

from microsandbox import Sandbox, SandboxHandle, SandboxStatus

from runner.vm.mounts import STOP_TIMEOUT

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from microsandbox import ExecEvent, ExecHandle

    from runner.vm.host import VmCap

logger = logging.getLogger(__name__)

LIVE_STATUSES = (SandboxStatus.STARTING, SandboxStatus.RUNNING)


async def remove_shadow_root(shadow_root: Path | None, vm_name: str) -> None:
    """Remove a VM's shadow scratch root, logging an `OSError` at WARNING."""
    if shadow_root is None:
        return
    try:
        await asyncio.to_thread(shutil.rmtree, shadow_root)
    except OSError:
        logger.warning(
            "failed to remove VM shadow scratch",
            exc_info=True,
            extra={"vm": vm_name},
        )


class VmExec:
    """One exec inside a `Vm`: its event stream and a kill."""

    def __init__(self, handle: ExecHandle) -> None:
        self._handle = handle

    def __aiter__(self) -> AsyncIterator[ExecEvent]:
        return self._handle.__aiter__()

    async def kill(self) -> None:
        """Kill the exec, `MicrosandboxError` propagating."""
        await self._handle.kill()


class Vm:
    """One microVM, over an SDK `Sandbox` (created) or `SandboxHandle` (looked up)."""

    def __init__(
        self,
        name: str,
        handle: Sandbox | SandboxHandle,
        *,
        created: bool,
        cap: VmCap | None = None,
        shadow_root: Path | None = None,
        labels: dict[str, str] | None = None,
        workdir: str | None = None,
    ) -> None:
        self.name = name
        self.shadow_root = shadow_root
        # The loop time the slot was reserved and the boot began, for metering.
        self.boot_started: float | None = None
        self._handle = handle
        self._created = created
        self._cap = cap
        self._holds_slot = created and cap is not None
        # A created `Sandbox` carries no status, so track it until this `Vm` stops it.
        self._status: SandboxStatus | None = SandboxStatus.RUNNING if created else None
        if created:
            self.labels: dict[str, str] = dict(labels or {})
            self.workdir: str | None = workdir
        else:
            config = cast("SandboxHandle", handle).config()
            self.labels = dict(config.get("labels") or {})
            raw_workdir = config.get("workdir")
            self.workdir = None if raw_workdir is None else str(raw_workdir)

    @property
    def status(self) -> SandboxStatus:
        """`RUNNING` for a created VM until its own stop, kill or destroy, else the
        handle's."""
        if self._status is not None:
            return self._status
        return cast("SandboxHandle", self._handle).status

    @property
    def live(self) -> bool:
        """Whether the VM is `STARTING` or `RUNNING`."""
        return self.status in LIVE_STATUSES

    def _sandbox(self) -> Sandbox:
        if not self._created:
            msg = (
                f"VM {self.name!r} was looked up, not created by this host: "
                "the SDK's SandboxHandle has no exec, shell, fs or detach"
            )
            raise TypeError(msg)
        return cast("Sandbox", self._handle)

    def _release_slot(self) -> None:
        if self._holds_slot and self._cap is not None:
            self._holds_slot = False
            self._cap.release(self.name)

    async def exec_stream(
        self,
        cmd: str,
        args: list[str],
        *,
        cwd: str,
        timeout: float,  # noqa: ASYNC109 asyncio, not trio/anyio
    ) -> VmExec:
        """Start `cmd` in the guest, `MicrosandboxError` propagating."""
        handle = await self._sandbox().exec_stream(cmd, args, cwd=cwd, timeout=timeout)
        return VmExec(handle)

    async def shell(
        self,
        script: str,
        *,
        cwd: str,
        timeout: float,  # noqa: ASYNC109 asyncio, not trio/anyio
    ) -> None:
        """Run `script` in the guest shell to completion."""
        await self._sandbox().shell(script, cwd=cwd, timeout=timeout)

    async def write_text(self, path: str, text: str) -> None:
        """Write `text` to `path` through the guest filesystem."""
        await self._sandbox().fs.write(path, text.encode())

    async def mkdir(self, path: str) -> None:
        """Create the guest directory `path`."""
        await self._sandbox().fs.mkdir(path)

    async def detach(self) -> None:
        """Let the VM outlive this process, releasing its slot since `live_vm_names` now
        counts it."""
        await self._sandbox().detach()
        self._release_slot()

    async def stop(self, timeout: float) -> None:  # noqa: ASYNC109 asyncio, not trio/anyio
        """Stop the VM gracefully, `StopTimeoutError` when it will not."""
        await self._handle.stop(timeout=timeout)
        self._status = SandboxStatus.STOPPED

    async def kill(self, timeout: float) -> None:  # noqa: ASYNC109 asyncio, not trio/anyio
        """Kill the VM."""
        await self._handle.kill(timeout=timeout)
        self._status = SandboxStatus.STOPPED

    async def destroy(self, *, force: bool) -> None:
        """Destroy the VM, then release its slot and remove its shadow root even if the
        SDK call raised."""
        try:
            await self._handle.destroy(force=force, timeout=STOP_TIMEOUT)
            self._status = SandboxStatus.STOPPED
        finally:
            self._release_slot()
            shadow_root, self.shadow_root = self.shadow_root, None
            await remove_shadow_root(shadow_root, self.name)
