"""Unit tests for `MicroVMTransport`, the microsandbox SDK monkeypatched.

These tests patch the names bound inside `runner.transports.microvm`
(`Sandbox`, for `list_with`/`get`, and `check_vm_host`) and inside
`runner.vmlifecycle` (`Sandbox`, `Image`, `prepare_image`, the one module
`create_vm`'s `Sandbox.create` and `boot_probe` live in), not the
`microsandbox` package itself. They exercise real SDK types (`MountConfig`,
`SandboxStatus`, `MicrosandboxError`, ...).

`FakeSandboxHandle` stands in for both `Sandbox` (the live handle `create`
and the boot probe return) and `SandboxHandle` (what `get`/`list_with`
return). The real SDK has two classes, but every method this transport calls
on either one (`status`, `config`, `stop`, `kill`, `destroy`, `detach`,
`exec`) is common to both, so one fake covers both roles.
"""

from __future__ import annotations

import logging
import os
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from microsandbox import (
    HostPermissions,
    MicrosandboxError,
    MountKind,
    PullPolicy,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    SandboxStatus,
    StopTimeoutError,
)

from runner import control, vmguest, vmlifecycle
from runner.config import RunnerConfig
from runner.errors import LaunchError, RunnerBusyError, VmHostError, VmImageError
from runner.exechost.settings import VmSettings
from runner.transports import microvm
from runner.vmimage import PreparedImage
from runner.vmlifecycle import VmCap

# A real dir, since `vmguest.cache_mount` creates it and the mounts bind real paths.
CACHE = os.path.realpath(tempfile.mkdtemp(prefix="vm-cache-"))

WORKDIR = "/work/project"
JOB_ID = "job-1"


class _Rig(NamedTuple):
    config: RunnerConfig
    vm: VmSettings
    max_vms: int


def _rig(**overrides: object) -> _Rig:
    """Build a `microvm`-runtime `RunnerConfig`, its `VmSettings` and cap size.

    `vm_*` kwargs build the `VmSettings`, `max_vms` sizes the `VmCap`, the rest
    are `RunnerConfig` fields. vCPUs and memory are fixed because the
    host-resolved fallbacks read Linux-only `/proc`.
    """
    vm_overrides = {
        key.removeprefix("vm_"): overrides.pop(key)
        for key in list(overrides)
        if key.startswith("vm_")
    }
    vm_overrides.setdefault("image", "runner:loaded")
    vm_overrides.setdefault("pixi_dir", f"{CACHE}/pixi")
    vm_overrides.setdefault("run_cpus", 2)
    vm_overrides.setdefault("run_memory_mib", 2048)
    overrides.setdefault("local_runtime", "microvm")
    max_vms = overrides.pop("max_vms", 1)
    vm = VmSettings(**vm_overrides)  # type: ignore[arg-type]
    overrides.setdefault("pixi", vm.pixi_layout)
    config = RunnerConfig(**overrides)  # type: ignore[arg-type]
    return _Rig(config, vm, max_vms)  # type: ignore[arg-type]


def _new_transport(rig: _Rig) -> microvm.MicroVMTransport:
    """A transport over its own `VmCap` sized from `rig.max_vms`, answering busy at once."""
    return microvm.MicroVMTransport(rig.config, rig.vm, VmCap(rig.max_vms, 0.0))


def _started_transport(
    rig: _Rig | None = None,
) -> microvm.MicroVMTransport:
    """A transport with `image` already set, skipping the real `start()`."""
    transport = _new_transport(rig or _rig())
    transport.image = PreparedImage(
        ref="pypsa-app-vm:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )
    return transport


# --- fakes -------------------------------------------------------------------


class FakeSandboxHandle:
    """Stand-in for both `microsandbox.Sandbox` and `SandboxHandle`."""

    def __init__(
        self,
        parent: FakeSandboxSDK,
        *,
        name: str,
        status: SandboxStatus,
        labels: dict[str, str] | None = None,
        workdir: str | None = None,
    ) -> None:
        self._parent = parent
        self.name = name
        self.status = status
        self._labels = dict(labels) if labels else {}
        self._workdir = workdir
        self.stop_calls = 0
        self.kill_calls = 0
        self.destroy_calls = 0
        self.detached = False
        # Every `shell` call the transport makes on this handle, as
        # {"command": ..., "cwd": ...}. `_launch_wrapper` is the only caller.
        self.shell_calls: list[dict[str, Any]] = []

    def config(self) -> dict[str, Any]:
        cfg: dict[str, Any] = {}
        if self._workdir is not None:
            cfg["workdir"] = self._workdir
        if self._labels:
            cfg["labels"] = self._labels
        return cfg

    async def exec(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs

    async def shell(
        self,
        command: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
    ) -> None:
        del timeout
        self.shell_calls.append({"command": command, "cwd": cwd})

    async def stop(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        self.stop_calls += 1
        self.status = SandboxStatus.STOPPED

    async def kill(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        self.kill_calls += 1
        self.status = SandboxStatus.STOPPED

    async def destroy(
        self,
        *,
        force: bool = False,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
    ) -> None:
        del force, timeout
        self.destroy_calls += 1
        self._parent.handles.pop(self.name, None)

    async def detach(self) -> None:
        self.detached = True


class FakeSandboxPage:
    def __init__(
        self, sandboxes: list[FakeSandboxHandle], *, next_cursor: str | None = None
    ) -> None:
        self.sandboxes = sandboxes
        self.next_cursor = next_cursor


class FakeSandboxSDK:
    """Stand-in for `microsandbox.Sandbox`, an object bound to the module
    name `Sandbox` (every call site uses it exactly as the real static
    class, `Sandbox.create(...)`/`.get(...)`/`.list_with(...)`).

    `page_size`, when set, splits `list_with`'s matches across that many
    pages instead of always answering in one, so a test can drive a
    paginating caller (`_sweep`, `live_vm_names`) past its first
    `Sandbox.list_with` call.
    """

    def __init__(self, *, page_size: int | None = None) -> None:
        self.handles: dict[str, FakeSandboxHandle] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.create_error: type[BaseException] | None = None
        # The handle class `create` builds. A test overrides it to inject a
        # handle whose `shell` fails, exercising the wrapper-launch teardown.
        self.handle_cls: type[FakeSandboxHandle] = FakeSandboxHandle
        self.page_size = page_size
        self.list_with_cursors: list[str | None] = []

    async def create(self, name: str, **kwargs: Any) -> FakeSandboxHandle:
        self.create_calls.append({"name": name, **kwargs})
        if name in self.handles:
            msg = f"sandbox already exists: {name}"
            raise SandboxAlreadyExistsError(msg)
        if self.create_error is not None:
            error = self.create_error
            raise error("boom")
        handle = self.handle_cls(
            self,
            name=name,
            status=SandboxStatus.RUNNING,
            labels=kwargs.get("labels"),
            workdir=kwargs.get("workdir"),
        )
        self.handles[name] = handle
        return handle

    async def get(self, name: str) -> FakeSandboxHandle:
        handle = self.handles.get(name)
        if handle is None:
            msg = f"sandbox not found: {name}"
            raise SandboxNotFoundError(msg)
        return handle

    async def list_with(
        self,
        *,
        cursor: str | None = None,
        limit: int | None = None,
        labels: dict[str, str] | None = None,
    ) -> FakeSandboxPage:
        del limit
        self.list_with_cursors.append(cursor)
        matching = sorted(
            (
                h
                for h in self.handles.values()
                if labels is None
                or all(
                    h.config().get("labels", {}).get(k) == v for k, v in labels.items()
                )
            ),
            key=lambda h: h.name,
        )
        # A name-based cursor (the last name a caller has seen), not an
        # index. Recomputed fresh from the live dict on every call, so it
        # stays correct even when the caller destroys sandboxes between
        # pages (as `_sweep` does). An index would skip or repeat entries
        # once earlier ones are removed out from under it.
        if cursor is not None:
            matching = [h for h in matching if h.name > cursor]
        if self.page_size is None:
            return FakeSandboxPage(matching)
        page_items = matching[: self.page_size]
        next_cursor = page_items[-1].name if len(matching) > self.page_size else None
        return FakeSandboxPage(page_items, next_cursor=next_cursor)


class FakeImage:
    """Stand-in for `microsandbox.Image`, only the two statics `microvm.py` uses."""

    def __init__(self, digest: str | None = "sha256:deadbeef") -> None:
        self.digest = digest
        self.oci_calls: list[str] = []

    def oci(
        self,
        reference: str,
        *,
        root_disk: Any = None,
        upper_size_mib: int | None = None,
    ) -> str:
        del root_disk, upper_size_mib
        self.oci_calls.append(reference)
        return f"oci:{reference}"

    async def get(self, reference: str) -> Any:
        class _Handle:
            manifest_digest = self.digest

        del reference
        return _Handle()


@pytest.fixture
def fake_sandbox(monkeypatch: pytest.MonkeyPatch) -> FakeSandboxSDK:
    sandbox = FakeSandboxSDK()
    monkeypatch.setattr(microvm, "Sandbox", sandbox)
    monkeypatch.setattr(vmlifecycle, "Sandbox", sandbox)
    return sandbox


@pytest.fixture
def fake_image(monkeypatch: pytest.MonkeyPatch) -> FakeImage:
    image = FakeImage()
    monkeypatch.setattr(vmlifecycle, "Image", image)
    return image


@pytest.fixture(autouse=True)
def _ok_host_and_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts from a host and image that check out. A test that
    exercises a refusal overrides one of these two names itself."""
    monkeypatch.setattr(microvm, "check_vm_host", lambda: None)

    async def _prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del setting
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.NEVER, digest="sha256:cafe"
        )

    monkeypatch.setattr(vmlifecycle, "prepare_image", _prepare_image)


@pytest.fixture(autouse=True)
def _shadow_root_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Redirect `_shadow_root`'s base directory into pytest's own tmp_path,
    so a test never touches the real system temp directory."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))


# --- run_volumes / run_env ----------------------------------------------------


class TestRunVolumes:
    def test_seven_paths_with_every_cache_set(self, tmp_path: Path) -> None:
        rig = _rig(
            cache_dir=f"{CACHE}/shared", vm_download_cache_dir=f"{CACHE}/downloads"
        )
        volumes = microvm.run_volumes(
            WORKDIR, JOB_ID, rig.config, rig.vm, tmp_path / "shadow"
        )
        assert len(volumes) == 7

    def test_five_paths_without_optional_caches(self, tmp_path: Path) -> None:
        rig = _rig()
        volumes = microvm.run_volumes(
            WORKDIR, JOB_ID, rig.config, rig.vm, tmp_path / "shadow"
        )
        assert len(volumes) == 5

    def test_env_store_is_read_only_with_exec_and_the_package_cache_is_absent(
        self, tmp_path: Path
    ) -> None:
        rig = _rig()
        volumes = microvm.run_volumes(
            WORKDIR, JOB_ID, rig.config, rig.vm, tmp_path / "shadow"
        )
        envs = volumes[f"{CACHE}/pixi/envs"]
        assert envs.bind == f"{CACHE}/pixi/envs"
        assert envs.readonly is True
        assert envs.noexec is not True
        assert f"{CACHE}/pixi/cache" not in volumes

    def test_every_entry_is_bind_mirror_with_no_override_uid(
        self, tmp_path: Path
    ) -> None:
        rig = _rig(
            cache_dir=f"{CACHE}/shared", vm_download_cache_dir=f"{CACHE}/downloads"
        )
        volumes = microvm.run_volumes(
            WORKDIR, JOB_ID, rig.config, rig.vm, tmp_path / "shadow"
        )
        for mount in volumes.values():
            assert mount.kind == MountKind.BIND
            assert mount.host_permissions == HostPermissions.MIRROR
            assert mount.override_uid is None

    def test_git_dir_is_read_only(self, tmp_path: Path) -> None:
        rig = _rig()
        volumes = microvm.run_volumes(
            WORKDIR, JOB_ID, rig.config, rig.vm, tmp_path / "shadow"
        )
        git_mount = volumes[f"{WORKDIR}/.git"]
        assert git_mount.readonly is True
        assert git_mount.noexec is True
        assert git_mount.nosuid is True
        assert git_mount.nodev is True

    def test_control_dir_is_the_only_real_path_under_app_dir(
        self, tmp_path: Path
    ) -> None:
        """`.pypsa-app` itself is shadowed by a throwaway scratch. Only the
        run's own control dir nested under it binds back to a real host
        path, which is what makes it the one path under `.pypsa-app` a write
        actually persists through.
        """
        rig = _rig()
        shadow_root = tmp_path / "shadow"
        volumes = microvm.run_volumes(WORKDIR, JOB_ID, rig.config, rig.vm, shadow_root)
        app_dir_key = f"{WORKDIR}/{control.APP_DIR}"
        control_key = str(control.control_dir(WORKDIR, JOB_ID))
        assert volumes[app_dir_key].bind == str(shadow_root / "app_dir")
        assert volumes[control_key].bind == control_key

    def test_control_dir_binds_the_real_path_through_a_symlinked_workdir(
        self, tmp_path: Path
    ) -> None:
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real)
        workdir = str(link / "project")
        (real / "project").mkdir()
        rig = _rig()

        volumes = microvm.run_volumes(
            workdir, JOB_ID, rig.config, rig.vm, tmp_path / "shadow"
        )

        control_key = str(control.control_dir(workdir, JOB_ID))
        assert volumes[control_key].bind == os.path.realpath(control_key)
        assert volumes[control_key].bind.startswith(str(real.resolve()))
        assert volumes[workdir].bind == str((real / "project").resolve())


class TestRunEnv:
    def test_exactly_four_guest_keys(self) -> None:
        rig = _rig(vm_pixi_dir=f"{CACHE}/pixi")
        env = microvm.run_env(rig.vm)
        assert env == {
            "HOME": vmguest.GUEST_HOME,
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
        }

    def test_vm_env_added_but_never_overrides_guest_keys(self) -> None:
        rig = _rig(
            vm_pixi_dir=f"{CACHE}/pixi",
            vm_run_env={"GRB_LICENSE_FILE": "/lic", "PATH": "/evil"},
        )
        env = microvm.run_env(rig.vm)
        assert env["GRB_LICENSE_FILE"] == "/lic"
        assert len(env) == 5
        assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin"


# --- spawn_detached ------------------------------------------------------------


class TestSpawnDetached:
    async def test_boots_idle_then_daemonises_the_wrapper(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        transport = _started_transport()
        script = str(tmp_path / "run.sh")

        await transport.spawn_detached(
            script, job_id=JOB_ID, workdir=WORKDIR, max_duration=3600
        )

        [call] = fake_sandbox.create_calls
        assert call["name"] == f"run-{JOB_ID}"
        # The VM boots idle; the wrapper is not its main command.
        assert "cmd" not in call
        assert call["labels"] == {
            microvm.LABEL_KIND: "run",
            microvm.LABEL_JOB: JOB_ID,
            microvm.LABEL_WORKDIR: WORKDIR,
        }
        assert call["max_duration"] == 3600
        assert call["detached"] is True
        assert call["ephemeral"] is False

        # The wrapper is daemonised in-guest by a follow-up shell call, then
        # the sandbox is detached.
        handle = fake_sandbox.handles[f"run-{JOB_ID}"]
        [shell_call] = handle.shell_calls
        assert shell_call["command"] == (
            f"setsid bash {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
        )
        assert shell_call["cwd"] == WORKDIR
        assert handle.detached is True

    async def test_wrapper_launch_failure_tears_down_the_sandbox(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A booted VM whose in-guest wrapper launch fails must be destroyed
        before the `LaunchError` propagates, or it would hold a `max_vms`
        slot until the next boot sweep.
        """
        del fake_image

        class _FailingShellHandle(FakeSandboxHandle):
            async def shell(
                self,
                command: str,
                *,
                cwd: str | None = None,
                timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK
            ) -> None:
                del command, cwd, timeout
                msg = "shell failed"
                raise MicrosandboxError(msg)

        fake_sandbox.handle_cls = _FailingShellHandle
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        # The sandbox was created, then destroyed on the failed launch.
        assert len(fake_sandbox.create_calls) == 1
        assert name not in fake_sandbox.handles
        assert any(
            r.levelno == logging.WARNING and r.job_id == JOB_ID for r in caplog.records
        )

    async def test_raises_runner_busy_at_the_cap(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        rig = _rig(max_vms=1)
        transport = _started_transport(rig)
        fake_sandbox.handles["run-other"] = FakeSandboxHandle(
            fake_sandbox,
            name="run-other",
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "run"},
        )

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )
        assert fake_sandbox.create_calls == []

    async def test_running_duplicate_is_treated_as_success(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        """At the default `max_vms=1`, this job's own live sandbox must not
        count against the cap it is not actually consuming a new slot for,
        or an idempotent relaunch of an already-running job would wrongly
        raise `RunnerBusyError` instead of succeeding as a no-op.
        """
        del fake_image
        transport = _started_transport(_rig(max_vms=1))
        name = microvm.vm_name(JOB_ID)
        fake_sandbox.handles[name] = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "run"},
        )

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        # The first create attempt failed with "already exists". No second
        # attempt was made for a duplicate that is already live.
        assert len(fake_sandbox.create_calls) == 1

    async def test_stopped_duplicate_is_destroyed_and_recreated(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        transport = _started_transport(_rig(max_vms=1))
        name = microvm.vm_name(JOB_ID)
        stale = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.STOPPED,
            labels={microvm.LABEL_KIND: "run"},
        )
        fake_sandbox.handles[name] = stale

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert stale.destroy_calls == 1
        assert len(fake_sandbox.create_calls) == 2
        assert fake_sandbox.handles[name].status == SandboxStatus.RUNNING

    async def test_generic_microsandbox_error_becomes_launch_error_with_warning(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        del fake_image
        fake_sandbox.create_error = MicrosandboxError
        transport = _started_transport()

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None

    async def test_generic_microsandbox_error_on_recreate_becomes_launch_error(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The same mapping applies to the recreate attempt in
        `_replace_stale_vm`, reached via a stale duplicate's `create`
        raising `SandboxAlreadyExistsError` first."""
        del fake_image
        name = microvm.vm_name(JOB_ID)
        fake_sandbox.handles[name] = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.STOPPED
        )
        fake_sandbox.create_error = MicrosandboxError
        transport = _started_transport()

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None


# --- is_alive / terminate / release --------------------------------------------


class TestIsAlive:
    async def test_true_for_starting_or_running(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        for status in (SandboxStatus.STARTING, SandboxStatus.RUNNING):
            fake_sandbox.handles[name] = FakeSandboxHandle(
                fake_sandbox, name=name, status=status
            )
            assert await transport.is_alive(JOB_ID, WORKDIR) is True

    async def test_false_for_other_statuses(self, fake_sandbox: FakeSandboxSDK) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        for status in (SandboxStatus.STOPPED, SandboxStatus.CRASHED):
            fake_sandbox.handles[name] = FakeSandboxHandle(
                fake_sandbox, name=name, status=status
            )
            assert await transport.is_alive(JOB_ID, WORKDIR) is False

    async def test_false_when_sandbox_not_found(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        del fake_sandbox
        transport = _started_transport()
        assert await transport.is_alive(JOB_ID, WORKDIR) is False

    async def test_no_handle_is_alive_inside_the_launch_window(
        self, fake_sandbox: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        del fake_sandbox
        transport = _started_transport()
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")

        assert await transport.is_alive(JOB_ID, workdir) is True

    async def test_no_handle_is_dead_outside_the_launch_window(
        self, fake_sandbox: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        del fake_sandbox
        transport = _started_transport()
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")
        past = time.time() - 3600
        os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, workdir) is False

    async def test_launch_timeout_comes_from_the_config(
        self, fake_sandbox: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        del fake_sandbox
        transport = _started_transport(_rig(launch_timeout=1000.0))
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")
        past = time.time() - 500
        os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, workdir) is True


class TestProbe:
    async def test_none_when_kvm_is_available(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(microvm, "kvm_available", lambda: True)

        assert await _new_transport(_rig()).probe() is None

    async def test_names_the_missing_kvm_otherwise(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(microvm, "kvm_available", lambda: False)

        assert (
            await _new_transport(_rig()).probe() == "KVM is not available on this host"
        )


class TestTerminate:
    async def test_force_maps_to_kill(self, fake_sandbox: FakeSandboxSDK) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        handle = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.RUNNING
        )
        fake_sandbox.handles[name] = handle

        result = await transport.terminate(JOB_ID, WORKDIR, force=True)

        assert result is True
        assert handle.kill_calls == 1
        assert handle.stop_calls == 0

    async def test_default_maps_to_stop(self, fake_sandbox: FakeSandboxSDK) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        handle = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.RUNNING
        )
        fake_sandbox.handles[name] = handle

        result = await transport.terminate(JOB_ID, WORKDIR)

        assert result is True
        assert handle.stop_calls == 1
        assert handle.kill_calls == 0

    async def test_default_escalates_to_kill_when_stop_times_out(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        handle = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.RUNNING
        )

        async def stop(timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
            del timeout
            handle.stop_calls += 1
            raise StopTimeoutError(name)

        handle.stop = stop  # type: ignore[method-assign]
        fake_sandbox.handles[name] = handle

        assert await transport.terminate(JOB_ID, WORKDIR) is True
        assert handle.stop_calls == 1
        assert handle.kill_calls == 1

    async def test_false_when_not_found(self, fake_sandbox: FakeSandboxSDK) -> None:
        del fake_sandbox
        transport = _started_transport()
        assert await transport.terminate(JOB_ID, WORKDIR) is False

    async def test_missing_sandbox_records_the_job_id(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        del fake_sandbox
        transport = _started_transport()

        await transport.terminate(JOB_ID, WORKDIR)

        assert JOB_ID in transport._cancelled_during_launch

    async def test_booting_sandbox_stop_cannot_reach_records_the_job_id(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        """`Sandbox.get` lists a VM still booting before `stop` can reach
        it; that cancel must leave the tombstone, not raise."""
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        handle = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.STARTING
        )

        async def stop(timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
            del timeout
            raise SandboxNotFoundError(name)

        handle.stop = stop  # type: ignore[method-assign]
        fake_sandbox.handles[name] = handle

        assert await transport.terminate(JOB_ID, WORKDIR) is False
        assert JOB_ID in transport._cancelled_during_launch

    async def test_live_sandbox_is_not_recorded(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        fake_sandbox.handles[name] = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.RUNNING
        )

        await transport.terminate(JOB_ID, WORKDIR)

        assert JOB_ID not in transport._cancelled_during_launch


class TestCancelDuringLaunch:
    """A cancel that lands while the run VM is still being created must
    still win. `spawn_detached` checks the tombstone `terminate` left after
    `_create_vm` returns and, finding it, destroys the sandbox it just
    booted instead of handing it off to the wrapper launch.
    """

    async def test_terminate_landing_during_boot_destroys_the_fresh_sandbox_and_raises(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The real race, `terminate` runs concurrently with `spawn_detached`
        and lands while `_create_vm` is still in flight, finding no
        sandbox yet (recording the tombstone) a moment before one exists.

        The fake SDK's `create` resolves instantly with no real await gap for
        a concurrent task to land in, so the race is reproduced by calling
        `terminate` from inside `create` itself, before the handle is
        registered, exactly the ordering a real, slower boot would allow.
        """
        del fake_image
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        real_create = fake_sandbox.create
        created_handles: list[FakeSandboxHandle] = []

        async def _create_with_concurrent_cancel(
            create_name: str, **kwargs: Any
        ) -> FakeSandboxHandle:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            handle = await real_create(create_name, **kwargs)
            created_handles.append(handle)
            return handle

        monkeypatch.setattr(fake_sandbox, "create", _create_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="cancelled while its VM was starting"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        # The sandbox was created, then destroyed, and never handed off to
        # the wrapper launch (no `detach()`/`shell()` call recorded on it).
        [handle] = created_handles
        assert handle.shell_calls == []
        assert handle.detached is False
        assert name not in fake_sandbox.handles
        assert JOB_ID not in transport._cancelled_during_launch

    async def test_spawn_detached_without_a_prior_terminate_is_unaffected(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        handle = fake_sandbox.handles[name]
        assert handle.detached is True
        assert len(handle.shell_calls) == 1

    async def test_terminate_on_a_live_sandbox_does_not_affect_a_later_spawn(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        """A `terminate` that finds a live sandbox (a normal cancel of an
        already-running job) must not poison a later, unrelated relaunch
        attempt for the same job id.
        """
        del fake_image
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        fake_sandbox.handles[name] = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.RUNNING
        )

        assert await transport.terminate(JOB_ID, WORKDIR) is True
        # The live sandbox is gone now (stopped, not destroyed by terminate
        # itself). Simulate it having exited and been released, then relaunch.
        del fake_sandbox.handles[name]

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        handle = fake_sandbox.handles[name]
        assert handle.detached is True

    async def test_runner_busy_at_the_cap_still_clears_a_concurrent_tombstone(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`RunnerBusyError` never reaches the post-create tombstone check
        (there is no sandbox to create), so that raise must discard any
        tombstone a concurrent `terminate` recorded itself, or a job id that
        keeps losing the race to `max_vms` would leak the set entry forever.
        """
        del fake_image
        rig = _rig(max_vms=1)
        transport = _started_transport(rig)
        fake_sandbox.handles["run-other"] = FakeSandboxHandle(
            fake_sandbox,
            name="run-other",
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "run"},
        )
        real_names = vmlifecycle.live_vm_names

        async def _names_with_concurrent_cancel() -> set[str]:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            return await real_names()

        monkeypatch.setattr(vmlifecycle, "live_vm_names", _names_with_concurrent_cancel)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert JOB_ID not in transport._cancelled_during_launch

    async def test_full_cap_raises_runner_busy_and_never_creates_a_vm(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
    ) -> None:
        """A call VM holds a slot of the same cap, so a run spawn answers busy."""
        del fake_image
        fake_sandbox.handles["call-other"] = FakeSandboxHandle(
            fake_sandbox,
            name="call-other",
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "call"},
        )
        transport = _started_transport(_rig(max_vms=1))

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert fake_sandbox.create_calls == []

    async def test_generic_create_error_still_clears_a_concurrent_tombstone(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The `_create_vm` `MicrosandboxError` handler also never
        reaches the post-create tombstone check, so it must discard any
        tombstone a concurrent `terminate` recorded itself too.
        """
        del fake_image
        transport = _started_transport()
        real_create = fake_sandbox.create

        async def _create_with_concurrent_cancel(
            name: str, **kwargs: Any
        ) -> FakeSandboxHandle:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            return await real_create(name, **kwargs)

        fake_sandbox.create_error = MicrosandboxError
        monkeypatch.setattr(fake_sandbox, "create", _create_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="The run VM failed to start"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert JOB_ID not in transport._cancelled_during_launch


class TestRelease:
    async def test_clears_a_recorded_tombstone(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        """`release` is the guaranteed run teardown (every run reaches it
        eventually), so it is also the backstop that bounds
        `_cancelled_during_launch`. A tombstone no `spawn_detached` ever
        consumed must not live forever.
        """
        del fake_sandbox
        transport = _started_transport()
        await transport.terminate(JOB_ID, WORKDIR)
        assert JOB_ID in transport._cancelled_during_launch

        await transport.release(JOB_ID, WORKDIR)

        assert JOB_ID not in transport._cancelled_during_launch

    async def test_destroys_and_removes_shadow_dir(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        handle = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.STOPPED
        )
        fake_sandbox.handles[name] = handle
        shadow_root = microvm._shadow_root(JOB_ID)
        shadow_root.mkdir(parents=True, exist_ok=True)
        (shadow_root / "marker").write_text("x")

        await transport.release(JOB_ID, WORKDIR)

        assert handle.destroy_calls == 1
        assert not shadow_root.exists()

    async def test_swallows_a_not_found(self, fake_sandbox: FakeSandboxSDK) -> None:
        del fake_sandbox
        transport = _started_transport()
        await transport.release(JOB_ID, WORKDIR)

    async def test_swallows_a_microsandbox_error_from_destroy_with_a_warning(
        self, fake_sandbox: FakeSandboxSDK, caplog: pytest.LogCaptureFixture
    ) -> None:
        class _FailingDestroyHandle(FakeSandboxHandle):
            async def destroy(
                self,
                *,
                force: bool = False,
                timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
            ) -> None:
                del force, timeout
                msg = "destroy failed"
                raise MicrosandboxError(msg)

        transport = _started_transport()
        name = microvm.vm_name(JOB_ID)
        fake_sandbox.handles[name] = _FailingDestroyHandle(
            fake_sandbox, name=name, status=SandboxStatus.STOPPED
        )

        with caplog.at_level(logging.WARNING):
            await transport.release(JOB_ID, WORKDIR)  # must not raise

        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None


# --- start(): refusals ----------------------------------------------------------


class TestStartRefusals:
    async def test_vm_host_error_naming_kvm_propagates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise() -> None:
            msg = "KVM device /dev/kvm is missing or not accessible"
            raise VmHostError(msg)

        monkeypatch.setattr(microvm, "check_vm_host", _raise)
        transport = _new_transport(_rig())

        with pytest.raises(VmHostError, match="KVM device"):
            await transport.start()

    async def test_vm_host_error_naming_the_kernel_propagates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise() -> None:
            msg = "kernel 5.4 is older than 5.6"
            raise VmHostError(msg)

        monkeypatch.setattr(microvm, "check_vm_host", _raise)
        transport = _new_transport(_rig())

        with pytest.raises(VmHostError, match="kernel"):
            await transport.start()

    async def test_vm_image_error_from_prepare_image_propagates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _raise(setting: str, *, loaded_tag: str) -> PreparedImage:
            del loaded_tag
            msg = f"guest image {setting} could not be loaded: MicrosandboxError"
            raise VmImageError(msg)

        monkeypatch.setattr(vmlifecycle, "prepare_image", _raise)
        transport = _new_transport(_rig(vm_image="runner:loaded"))

        with pytest.raises(VmImageError, match="could not be loaded"):
            await transport.start()

    async def test_boot_probe_failure_raises_vm_image_error_naming_the_image(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage
    ) -> None:
        del fake_image
        fake_sandbox.create_error = MicrosandboxError
        transport = _new_transport(_rig(vm_image="runner:loaded"))

        with pytest.raises(
            VmImageError,
            match=r"^guest image pypsa-app-vm:loaded could not be booted: MicrosandboxError$",
        ):
            await transport.start()


# --- start(): the reattach sweep ------------------------------------------------


class TestStartSweep:
    async def test_destroys_a_stopped_sandbox(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage
    ) -> None:
        del fake_image
        name = "run-old"
        handle = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.STOPPED,
            labels={
                microvm.LABEL_KIND: "run",
                microvm.LABEL_JOB: "old",
                microvm.LABEL_WORKDIR: "/work/old",
            },
        )
        fake_sandbox.handles[name] = handle
        transport = _new_transport(_rig())

        await transport.start()

        assert handle.destroy_calls == 1
        assert name not in fake_sandbox.handles

    async def test_stops_and_destroys_an_orphan_with_no_run_script(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        workdir = tmp_path / "work"
        workdir.mkdir()
        name = "run-orphan"
        handle = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                microvm.LABEL_KIND: "run",
                microvm.LABEL_JOB: "orphan",
                microvm.LABEL_WORKDIR: str(workdir),
            },
        )
        fake_sandbox.handles[name] = handle
        transport = _new_transport(_rig())

        await transport.start()

        assert handle.stop_calls == 1
        assert handle.destroy_calls == 1
        assert name not in fake_sandbox.handles

    async def test_destroys_an_orphan_whose_stop_times_out(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        workdir = tmp_path / "work"
        workdir.mkdir()
        name = "run-orphan"
        handle = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                microvm.LABEL_KIND: "run",
                microvm.LABEL_JOB: "orphan",
                microvm.LABEL_WORKDIR: str(workdir),
            },
        )

        async def stop(timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
            del timeout
            raise StopTimeoutError(name)

        handle.stop = stop  # type: ignore[method-assign]
        fake_sandbox.handles[name] = handle
        transport = _new_transport(_rig())

        await transport.start()

        assert handle.destroy_calls == 1
        assert name not in fake_sandbox.handles

    async def test_keeps_a_sandbox_with_a_live_control_dir(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        workdir = tmp_path / "work"
        job_id = "live"
        ctl = Path(str(control.control_dir(str(workdir), job_id)))
        ctl.mkdir(parents=True)
        (ctl / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        name = f"run-{job_id}"
        handle = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                microvm.LABEL_KIND: "run",
                microvm.LABEL_JOB: job_id,
                microvm.LABEL_WORKDIR: str(workdir),
            },
        )
        fake_sandbox.handles[name] = handle
        transport = _new_transport(_rig())

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sandbox.handles

    async def test_falls_back_to_name_suffix_and_workdir_key_when_labels_absent(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        """Only `LABEL_KIND` (what `list_with` filters on) is set. The job id
        and workdir must come from the name's `run-` suffix and
        `config()["workdir"]` instead, per the SDK-echo uncertainty this
        module's docstring records."""
        del fake_image
        workdir = tmp_path / "work"
        job_id = "nolabels"
        ctl = Path(str(control.control_dir(str(workdir), job_id)))
        ctl.mkdir(parents=True)
        (ctl / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        name = f"run-{job_id}"
        handle = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "run"},
            workdir=str(workdir),
        )
        fake_sandbox.handles[name] = handle
        transport = _new_transport(_rig())

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sandbox.handles

    async def test_sets_image_digest_and_kvm_available(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage
    ) -> None:
        del fake_sandbox, fake_image
        transport = _new_transport(_rig())

        await transport.start()

        assert transport.image_digest == "sha256:cafe"
        assert transport.kvm_available is True


# --- pagination ----------------------------------------------------------------


class TestPagination:
    async def test_sweep_walks_every_page(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage
    ) -> None:
        del fake_image
        fake_sandbox.page_size = 1
        for i in range(3):
            name = f"run-old-{i}"
            fake_sandbox.handles[name] = FakeSandboxHandle(
                fake_sandbox,
                name=name,
                status=SandboxStatus.STOPPED,
                labels={microvm.LABEL_KIND: "run"},
            )
        transport = _new_transport(_rig())

        await transport.start()

        # Every one of the three handles, split across three one-item pages,
        # was destroyed. The sweep did not stop after the first page.
        assert fake_sandbox.handles == {}
        assert len(fake_sandbox.list_with_cursors) >= 3

    async def test_count_live_sandboxes_walks_every_page(
        self,
        fake_sandbox: FakeSandboxSDK,
        fake_image: FakeImage,
        tmp_path: Path,
    ) -> None:
        """`max_vms=3` with three pre-existing live sandboxes, split one per
        page. The cap only fires if `live_vm_names` totals every
        page rather than stopping at the first.
        """
        del fake_image
        fake_sandbox.page_size = 1
        for i in range(3):
            name = f"run-other-{i}"
            fake_sandbox.handles[name] = FakeSandboxHandle(
                fake_sandbox,
                name=name,
                status=SandboxStatus.RUNNING,
                labels={microvm.LABEL_KIND: "run"},
            )
        transport = _started_transport(_rig(max_vms=3))

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )
