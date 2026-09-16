"""Unit tests for `MicroVMTransport`, the microsandbox SDK monkeypatched.

`microvm.py` imports `microsandbox` at module level -- the module itself is
only ever imported once `local_runtime == "microvm"` is selected, deferred
from `build_backend`, so a top-level import there does not cost a local-mode
install anything (see the module's own docstring). These tests therefore
patch the names bound inside `snakedispatch.transports.microvm` directly
(`Sandbox`, `Image`, `check_vm_host`, `prepare_image`), not the `microsandbox`
package itself. Still gated on `pytest.importorskip("microsandbox")` since it
exercises real SDK types (`MountConfig`, `SandboxStatus`, `MicrosandboxError`,
...).

`FakeSandboxHandle` stands in for both `Sandbox` (the live handle `create`
and the boot probe return) and `SandboxHandle` (what `get`/`list_with`
return): the real SDK has two classes, but every method this transport calls
on either one (`status`, `config`, `stop`, `kill`, `destroy`, `detach`,
`exec`) is common to both, so one fake covers both roles.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("microsandbox")

from microsandbox import (
    HostPermissions,
    MicrosandboxError,
    MountKind,
    PullPolicy,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    SandboxStatus,
)

from snakedispatch import control
from snakedispatch.backend import LauncherBusyError
from snakedispatch.config import LauncherConfig
from snakedispatch.transports import microvm
from snakedispatch.vmhost import VmHostError
from snakedispatch.vmimage import PreparedImage, VmImageError

WORKDIR = "/work/project"
JOB_ID = "job-1"


def _config(**overrides: object) -> LauncherConfig:
    overrides.setdefault("transport", "process")
    overrides.setdefault("local_runtime", "microvm")
    overrides.setdefault("image", "runner:loaded")
    overrides.setdefault("pixi_cache_dir", "/cache/pixi")
    # Fixed rather than host-resolved (`resolved_vm_cpus`/`resolved_vm_memory_mib`
    # fall back to `host_cpu_count`/`host_memory_mib`, which read
    # Linux-only `/proc` and `os.sched_getaffinity`).
    overrides.setdefault("vm_cpus", 2)
    overrides.setdefault("vm_memory_mib", 2048)
    return LauncherConfig(**overrides)  # type: ignore[arg-type]


def _started_transport(
    config: LauncherConfig | None = None,
) -> microvm.MicroVMTransport:
    """A transport with `image` already set, skipping the real `start()`."""
    transport = microvm.MicroVMTransport(config or _config())
    transport.image = PreparedImage(
        ref="pypsa-app-runner:loaded",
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

    def config(self) -> dict[str, Any]:
        cfg: dict[str, Any] = {}
        if self._workdir is not None:
            cfg["workdir"] = self._workdir
        if self._labels:
            cfg["labels"] = self._labels
        return cfg

    async def exec(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs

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
    def __init__(self, sandboxes: list[FakeSandboxHandle]) -> None:
        self.sandboxes = sandboxes
        self.next_cursor: str | None = None


class FakeSandboxSDK:
    """Stand-in for `microsandbox.Sandbox`, an object bound to the module
    name `Sandbox` (every call site uses it exactly as the real static
    class, `Sandbox.create(...)`/`.get(...)`/`.list_with(...)`)."""

    def __init__(self) -> None:
        self.handles: dict[str, FakeSandboxHandle] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.create_error: type[BaseException] | None = None

    async def create(self, name: str, **kwargs: Any) -> FakeSandboxHandle:
        self.create_calls.append({"name": name, **kwargs})
        if name in self.handles:
            msg = f"sandbox already exists: {name}"
            raise SandboxAlreadyExistsError(msg)
        if self.create_error is not None:
            error = self.create_error
            raise error("boom")
        handle = FakeSandboxHandle(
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
        del cursor, limit
        matching = [
            h
            for h in self.handles.values()
            if labels is None
            or all(h.config().get("labels", {}).get(k) == v for k, v in labels.items())
        ]
        return FakeSandboxPage(matching)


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
    return sandbox


@pytest.fixture
def fake_image(monkeypatch: pytest.MonkeyPatch) -> FakeImage:
    image = FakeImage()
    monkeypatch.setattr(microvm, "Image", image)
    return image


@pytest.fixture(autouse=True)
def _ok_host_and_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts from a host and image that check out; a test that
    exercises a refusal overrides one of these two names itself."""
    monkeypatch.setattr(microvm, "check_vm_host", lambda: None)

    async def _prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del setting
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.NEVER, digest="sha256:cafe"
        )

    monkeypatch.setattr(microvm, "prepare_image", _prepare_image)


@pytest.fixture(autouse=True)
def _shadow_root_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Redirect `_shadow_root`'s base directory into pytest's own tmp_path,
    so a test never touches the real system temp directory."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))


# --- run_volumes / run_env ----------------------------------------------------


class TestRunVolumes:
    def test_seven_paths_with_every_cache_set(self, tmp_path: Path) -> None:
        config = _config(
            cache_dir="/cache/shared", download_cache_dir="/cache/downloads"
        )
        volumes = microvm.run_volumes(WORKDIR, JOB_ID, config, tmp_path / "shadow")
        assert len(volumes) == 7

    def test_five_paths_without_optional_caches(self, tmp_path: Path) -> None:
        config = _config()
        volumes = microvm.run_volumes(WORKDIR, JOB_ID, config, tmp_path / "shadow")
        assert len(volumes) == 5

    def test_every_entry_is_bind_mirror_with_no_override_uid(
        self, tmp_path: Path
    ) -> None:
        config = _config(
            cache_dir="/cache/shared", download_cache_dir="/cache/downloads"
        )
        volumes = microvm.run_volumes(WORKDIR, JOB_ID, config, tmp_path / "shadow")
        for mount in volumes.values():
            assert mount.kind == MountKind.BIND
            assert mount.host_permissions == HostPermissions.MIRROR
            assert mount.override_uid is None

    def test_git_dir_is_read_only(self, tmp_path: Path) -> None:
        config = _config()
        volumes = microvm.run_volumes(WORKDIR, JOB_ID, config, tmp_path / "shadow")
        git_mount = volumes[f"{WORKDIR}/.git"]
        assert git_mount.readonly is True
        assert git_mount.noexec is True
        assert git_mount.nosuid is True
        assert git_mount.nodev is True

    def test_control_dir_is_the_only_real_path_under_app_dir(
        self, tmp_path: Path
    ) -> None:
        """`.pypsa-app` itself is shadowed by a throwaway scratch; only the
        run's own control dir nested under it binds back to a real host
        path, which is what makes it the one path under `.pypsa-app` a write
        actually persists through.
        """
        config = _config()
        shadow_root = tmp_path / "shadow"
        volumes = microvm.run_volumes(WORKDIR, JOB_ID, config, shadow_root)
        app_dir_key = f"{WORKDIR}/{control.APP_DIR}"
        control_key = str(control.control_dir(WORKDIR, JOB_ID))
        assert volumes[app_dir_key].bind == str(shadow_root / "app_dir")
        assert volumes[control_key].bind == control_key


class TestRunEnv:
    def test_exactly_five_keys(self) -> None:
        config = _config(pixi_cache_dir="/cache/pixi")
        env = microvm.run_env(config)
        assert env == {
            "HOME": microvm.GUEST_HOME,
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PIXI_CACHE_DIR": "/cache/pixi",
            "PYTHONUNBUFFERED": "1",
        }


# --- spawn_detached ------------------------------------------------------------


class TestSpawnDetached:
    async def test_passes_cmd_labels_max_duration_and_detach_flags(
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
        assert call["cmd"] == ["bash", script]
        assert call["labels"] == {
            microvm.LABEL_KIND: "run",
            microvm.LABEL_JOB: JOB_ID,
            microvm.LABEL_WORKDIR: WORKDIR,
        }
        assert call["max_duration"] == 3600
        assert call["detached"] is True
        assert call["ephemeral"] is False
        assert fake_sandbox.handles[f"run-{JOB_ID}"].detached is True

    async def test_raises_launcher_busy_at_the_cap(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        config = _config(max_vms=1)
        transport = _started_transport(config)
        fake_sandbox.handles["run-other"] = FakeSandboxHandle(
            fake_sandbox,
            name="run-other",
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "run"},
        )

        with pytest.raises(LauncherBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )
        assert fake_sandbox.create_calls == []

    async def test_running_duplicate_is_treated_as_success(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        # max_vms=2 so the pre-existing duplicate itself does not trip the
        # cap check ahead of the duplicate-handling this test targets.
        transport = _started_transport(_config(max_vms=2))
        name = microvm.sandbox_name(JOB_ID)
        fake_sandbox.handles[name] = FakeSandboxHandle(
            fake_sandbox,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={microvm.LABEL_KIND: "run"},
        )

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        # The first create attempt failed with "already exists"; no second
        # attempt was made for a duplicate that is already live.
        assert len(fake_sandbox.create_calls) == 1

    async def test_stopped_duplicate_is_destroyed_and_recreated(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        del fake_image
        transport = _started_transport(_config(max_vms=2))
        name = microvm.sandbox_name(JOB_ID)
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


# --- is_alive / terminate / release --------------------------------------------


class TestIsAlive:
    async def test_true_for_starting_or_running(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        transport = _started_transport()
        name = microvm.sandbox_name(JOB_ID)
        for status in (SandboxStatus.STARTING, SandboxStatus.RUNNING):
            fake_sandbox.handles[name] = FakeSandboxHandle(
                fake_sandbox, name=name, status=status
            )
            assert await transport.is_alive(JOB_ID, WORKDIR) is True

    async def test_false_for_other_statuses(self, fake_sandbox: FakeSandboxSDK) -> None:
        transport = _started_transport()
        name = microvm.sandbox_name(JOB_ID)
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


class TestTerminate:
    async def test_force_maps_to_kill(self, fake_sandbox: FakeSandboxSDK) -> None:
        transport = _started_transport()
        name = microvm.sandbox_name(JOB_ID)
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
        name = microvm.sandbox_name(JOB_ID)
        handle = FakeSandboxHandle(
            fake_sandbox, name=name, status=SandboxStatus.RUNNING
        )
        fake_sandbox.handles[name] = handle

        result = await transport.terminate(JOB_ID, WORKDIR)

        assert result is True
        assert handle.stop_calls == 1
        assert handle.kill_calls == 0

    async def test_false_when_not_found(self, fake_sandbox: FakeSandboxSDK) -> None:
        del fake_sandbox
        transport = _started_transport()
        assert await transport.terminate(JOB_ID, WORKDIR) is False


class TestRelease:
    async def test_destroys_and_removes_shadow_dir(
        self, fake_sandbox: FakeSandboxSDK
    ) -> None:
        transport = _started_transport()
        name = microvm.sandbox_name(JOB_ID)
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


# --- start(): refusals ----------------------------------------------------------


class TestStartRefusals:
    async def test_vm_host_error_naming_kvm_propagates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise() -> None:
            msg = "KVM device /dev/kvm is missing or not accessible"
            raise VmHostError(msg)

        monkeypatch.setattr(microvm, "check_vm_host", _raise)
        transport = microvm.MicroVMTransport(_config())

        with pytest.raises(VmHostError, match="KVM device"):
            await transport.start()

    async def test_vm_host_error_naming_the_kernel_propagates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise() -> None:
            msg = "kernel 5.4 is older than 5.6"
            raise VmHostError(msg)

        monkeypatch.setattr(microvm, "check_vm_host", _raise)
        transport = microvm.MicroVMTransport(_config())

        with pytest.raises(VmHostError, match="kernel"):
            await transport.start()

    async def test_vm_image_error_from_prepare_image_propagates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _raise(setting: str, *, loaded_tag: str) -> PreparedImage:
            del loaded_tag
            msg = f"sandbox image {setting} could not be loaded: MicrosandboxError"
            raise VmImageError(msg)

        monkeypatch.setattr(microvm, "prepare_image", _raise)
        transport = microvm.MicroVMTransport(_config(image="runner:loaded"))

        with pytest.raises(VmImageError, match="could not be loaded"):
            await transport.start()

    async def test_boot_probe_failure_raises_vm_image_error_naming_the_image(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage
    ) -> None:
        del fake_image
        fake_sandbox.create_error = MicrosandboxError
        transport = microvm.MicroVMTransport(_config(image="runner:loaded"))

        with pytest.raises(
            VmImageError,
            match=r"^sandbox image runner:loaded could not be booted: MicrosandboxError$",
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
        transport = microvm.MicroVMTransport(_config())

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
        transport = microvm.MicroVMTransport(_config())

        await transport.start()

        assert handle.stop_calls == 1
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
        transport = microvm.MicroVMTransport(_config())

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sandbox.handles

    async def test_falls_back_to_name_suffix_and_workdir_key_when_labels_absent(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage, tmp_path: Path
    ) -> None:
        """Only `LABEL_KIND` (what `list_with` filters on) is set; the job id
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
        transport = microvm.MicroVMTransport(_config())

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sandbox.handles

    async def test_sets_image_digest_and_kvm_available(
        self, fake_sandbox: FakeSandboxSDK, fake_image: FakeImage
    ) -> None:
        del fake_sandbox, fake_image
        transport = microvm.MicroVMTransport(_config())

        await transport.start()

        assert transport.image_digest == "sha256:cafe"
        assert transport.kvm_available is True
