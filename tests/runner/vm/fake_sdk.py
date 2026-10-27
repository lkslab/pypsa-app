"""The one fake microsandbox SDK for the `runner.vm` suites.

`FakeSandbox` stands in for the SDK's `Sandbox`, with exec, fs and detach but
no `status` or `config()`. `FakeSandboxHandle` stands in for its `SandboxHandle`,
with `status` and `config()` but no exec, fs or detach. Both are views of one VM
state held on the `FakeSandbox`. `test_fake_fidelity.py` holds the fake to the
real SDK. `install_fake_sdk` binds the fakes to the names `runner.vm` imports
from `microsandbox`, real SDK types staying real.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from microsandbox import (
    ExecEventType,
    ImageNotFoundError,
    MicrosandboxError,
    PullPolicy,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    SandboxStatus,
)

from runner.vm.image import PreparedImage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest


class FakeExecEvent:
    """Stand-in for the SDK's `ExecEvent`."""

    def __init__(
        self,
        event_type: ExecEventType,
        data: bytes | None = None,
        code: int | None = None,
    ) -> None:
        self.event_type = event_type
        self.data = data
        self.code = code
        self.pid = None


class FakeExecHandle:
    """Stand-in for the SDK's `ExecHandle`, async-iterable over `events`."""

    def __init__(self, events: list[FakeExecEvent]) -> None:
        self._events = list(events)
        self.kill_calls = 0

    def __aiter__(self) -> AsyncIterator[FakeExecEvent]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[FakeExecEvent]:
        for event in self._events:
            yield event

    async def kill(self) -> None:
        self.kill_calls += 1


class FakeGuestFs:
    """Stand-in for `Sandbox.fs`, journaling into the handle's `log`."""

    def __init__(self, handle: FakeSandbox) -> None:
        self._handle = handle
        self.files: dict[str, bytes] = {}

    async def write(self, path: str, data: bytes) -> None:
        self._handle.log.append(("write", path, data))
        if self._handle.fail_writes:
            msg = f"write refused: {path}"
            raise MicrosandboxError(msg)
        self.files[path] = data

    async def mkdir(self, path: str) -> None:
        self._handle.log.append(("mkdir", path))
        if self._handle.fail_writes:
            msg = f"mkdir refused: {path}"
            raise MicrosandboxError(msg)


def _simulate(handle: FakeSandbox, cmd: str, args: list[str]) -> list[FakeExecEvent]:
    """The events of the few commands the fidelity suite runs, a missing binary ending in `FAILED`."""
    events: list[FakeExecEvent] = []
    if cmd in ("/bin/sh", "sh") and args[:1] == ["-c"]:
        code = 0
        for raw in args[1].split(";"):
            part = raw.strip()
            if part.startswith("echo "):
                body = part.removeprefix("echo ")
                kind = (
                    ExecEventType.STDERR
                    if body.endswith(" 1>&2")
                    else ExecEventType.STDOUT
                )
                text = body.removesuffix(" 1>&2")
                events.append(FakeExecEvent(kind, data=f"{text}\n".encode()))
            elif part.startswith("exit "):
                code = int(part.removeprefix("exit "))
                break
        events.append(FakeExecEvent(ExecEventType.EXITED, code=code))
    elif cmd in ("cat", "/bin/cat"):
        code = 0
        for path in args:
            data = handle.fs.files.get(path)
            if data is None:
                events.append(
                    FakeExecEvent(ExecEventType.STDERR, data=b"cat: no such file\n")
                )
                code = 1
            else:
                events.append(FakeExecEvent(ExecEventType.STDOUT, data=data))
        events.append(FakeExecEvent(ExecEventType.EXITED, code=code))
    else:
        events.append(
            FakeExecEvent(ExecEventType.FAILED, data=f"no such file: {cmd}".encode())
        )
    return events


class FakeSandbox:
    """Stand-in for `microsandbox.Sandbox`, the VM's state and the calls on it."""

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
        self.vm_name = name
        self.vm_status = status
        self.vm_labels = dict(labels) if labels else {}
        self.vm_workdir = workdir
        self.fail_writes = parent.fail_writes
        self.fs = FakeGuestFs(self)
        self.log: list[tuple[Any, ...]] = []
        self.exec_calls: list[dict[str, Any]] = []
        self.exec_handles: list[FakeExecHandle] = []
        self.shell_calls: list[dict[str, Any]] = []
        self.shell_error: BaseException | None = None
        self.stop_calls = 0
        self.stop_error: BaseException | None = None
        self.kill_calls = 0
        self.destroy_calls = 0
        self.destroy_error: BaseException | None = None
        self.destroy_kwargs: list[dict[str, Any]] = []
        self.detach_error: BaseException | None = None
        self.detached = False

    async def name(self) -> str:
        return self.vm_name

    def config(self) -> dict[str, Any]:
        """The config the looked-up handle reports, not a `Sandbox` method."""
        cfg: dict[str, Any] = {}
        if self.vm_workdir is not None:
            cfg["workdir"] = self.vm_workdir
        if self.vm_labels:
            cfg["labels"] = self.vm_labels
        return cfg

    async def exec(
        self,
        cmd: str,
        args: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self.exec_calls.append({"cmd": cmd, "args": args, **kwargs})
        if self._parent.exec_error is not None:
            raise self._parent.exec_error

    async def exec_stream(
        self,
        cmd: str,
        args: list[str] | None = None,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
        **kwargs: Any,
    ) -> FakeExecHandle:
        self.exec_calls.append(
            {"cmd": cmd, "args": args, "cwd": cwd, "timeout": timeout, **kwargs}
        )
        if self._parent.exec_error is not None:
            raise self._parent.exec_error
        events = self._parent.exec_events
        if events is None:
            events = _simulate(self, cmd, list(args or []))
        handle = FakeExecHandle(events)
        self.exec_handles.append(handle)
        return handle

    async def shell(
        self,
        script: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
        **kwargs: Any,
    ) -> None:
        del kwargs
        self.shell_calls.append({"command": script, "cwd": cwd, "timeout": timeout})
        if self.shell_error is not None:
            raise self.shell_error

    async def stop(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        self.vm_status = SandboxStatus.STOPPED

    async def kill(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        self.kill_calls += 1
        self.vm_status = SandboxStatus.STOPPED

    async def destroy(
        self,
        *,
        force: bool = False,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
    ) -> None:
        self.destroy_calls += 1
        self.destroy_kwargs.append({"force": force, "timeout": timeout})
        if self.destroy_error is not None:
            raise self.destroy_error
        self._parent.handles.pop(self.vm_name, None)

    async def detach(self) -> None:
        if self.detach_error is not None:
            raise self.detach_error
        self.detached = True


class FakeSandboxHandle:
    """Stand-in for `microsandbox.SandboxHandle`, a view of one `FakeSandbox`."""

    def __init__(self, sandbox: FakeSandbox) -> None:
        self._sandbox = sandbox

    @property
    def name(self) -> str:
        return self._sandbox.vm_name

    @property
    def status(self) -> SandboxStatus:
        return self._sandbox.vm_status

    def config(self) -> dict[str, Any]:
        return self._sandbox.config()

    async def connect(self, timeout: float | None = None) -> FakeSandbox:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        return self._sandbox

    async def stop(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        await self._sandbox.stop(timeout)

    async def kill(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        await self._sandbox.kill(timeout)

    async def destroy(
        self,
        *,
        force: bool = False,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
    ) -> None:
        await self._sandbox.destroy(force=force, timeout=timeout)


class FakeSandboxPage:
    """Stand-in for `SandboxPage`."""

    def __init__(
        self, sandboxes: list[FakeSandboxHandle], next_cursor: str | None = None
    ) -> None:
        self.sandboxes = sandboxes
        self.next_cursor = next_cursor


class FakeSandboxSDK:
    """Stand-in for the static `microsandbox.Sandbox` class.

    `page_size` splits `list_with`'s matches across pages. The switches apply to
    every handle `create` builds afterwards.
    """

    def __init__(self, *, page_size: int | None = None) -> None:
        self.handles: dict[str, FakeSandbox] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.create_error: type[BaseException] | None = None
        # None simulates the commands `_simulate` knows, a list answers every exec_stream.
        self.exec_events: list[FakeExecEvent] | None = None
        self.exec_error: BaseException | None = None
        self.fail_writes = False
        self.shell_error: BaseException | None = None
        self.detach_error: BaseException | None = None
        self.page_size = page_size
        self.list_with_cursors: list[str | None] = []
        self.image: FakeImage | None = None

    def set_status(self, name: str, status: SandboxStatus) -> None:
        """Move the VM `name` to `status`, as the host's own lifecycle would."""
        self.handles[name].vm_status = status

    async def create(self, name: str, **kwargs: Any) -> FakeSandbox:
        self.create_calls.append({"name": name, **kwargs})
        if name in self.handles:
            msg = f"sandbox already exists: {name}"
            raise SandboxAlreadyExistsError(msg)
        if self.create_error is not None:
            raise self.create_error("boom")
        handle = FakeSandbox(
            self,
            name=name,
            status=SandboxStatus.RUNNING,
            labels=kwargs.get("labels"),
            workdir=kwargs.get("workdir"),
        )
        handle.shell_error = self.shell_error
        handle.detach_error = self.detach_error
        self.handles[name] = handle
        return handle

    async def get(self, name: str) -> FakeSandboxHandle:
        sandbox = self.handles.get(name)
        if sandbox is None:
            msg = f"sandbox not found: {name}"
            raise SandboxNotFoundError(msg)
        return FakeSandboxHandle(sandbox)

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
                or all(h.vm_labels.get(k) == v for k, v in labels.items())
            ),
            key=lambda h: h.vm_name,
        )
        # A name cursor, so destroying handles between pages cannot skip or repeat entries.
        if cursor is not None:
            matching = [h for h in matching if h.vm_name > cursor]
        if self.page_size is None:
            return FakeSandboxPage([FakeSandboxHandle(h) for h in matching])
        page_items = matching[: self.page_size]
        next_cursor = page_items[-1].vm_name if len(matching) > self.page_size else None
        return FakeSandboxPage(
            [FakeSandboxHandle(h) for h in page_items], next_cursor=next_cursor
        )


class FakeImageHandle:
    """Stand-in for `ImageHandle`."""

    def __init__(self, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


class FakeImage:
    """Stand-in for `microsandbox.Image`, the statics `runner.vm` uses."""

    def __init__(
        self,
        digest: str | None = "sha256:deadbeef",
        fail_get: bool = False,  # noqa: FBT001, FBT002 mirrors the interface the suites construct it with
        fail_get_not_found: bool = False,  # noqa: FBT001, FBT002
        fail_load: bool = False,  # noqa: FBT001, FBT002
    ) -> None:
        self.digest = digest
        self.fail_get = fail_get
        self.fail_get_not_found = fail_get_not_found
        self.fail_load = fail_load
        self.load_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []
        self.oci_calls: list[str] = []
        self.oci_root_disks: list[Any] = []

    async def load(self, input_path: str, *, tag: str | None = None) -> list[Any]:
        self.load_calls.append({"input_path": input_path, "tag": tag})
        if self.fail_load:
            msg = "load failed"
            raise MicrosandboxError(msg)
        return [FakeImageHandle(self.digest)]

    async def get(self, reference: str) -> FakeImageHandle:
        self.get_calls.append(reference)
        if self.fail_get_not_found:
            msg = "Image reference could not be resolved"
            raise ImageNotFoundError(msg)
        if self.fail_get:
            msg = "digest lookup failed"
            raise MicrosandboxError(msg)
        return FakeImageHandle(self.digest)

    def oci(
        self,
        reference: str,
        *,
        root_disk: Any = None,
        upper_size_mib: int | None = None,
    ) -> str:
        del upper_size_mib
        self.oci_calls.append(reference)
        self.oci_root_disks.append(root_disk)
        return f"oci:{reference}"


def fake_prepared_image(
    ref: str = "ghcr.io/example/guest:latest",
    pull_policy: PullPolicy = PullPolicy.IF_MISSING,
    digest: str | None = "sha256:deadbeef",
) -> PreparedImage:
    """A `PreparedImage` for tests that skip `prepare_image`."""
    return PreparedImage(ref=ref, pull_policy=pull_policy, digest=digest)


def install_fake_sdk(
    monkeypatch: pytest.MonkeyPatch,
    *,
    sdk: FakeSandboxSDK | None = None,
    image: FakeImage | None = None,
) -> FakeSandboxSDK:
    """Bind the fakes to every SDK name `runner.vm` imports and silence the host check."""
    sdk = sdk or FakeSandboxSDK()
    image = image or FakeImage()
    sdk.image = image
    monkeypatch.setattr("runner.vm.host.Sandbox", sdk)
    monkeypatch.setattr("runner.vm.image.Sandbox", sdk)
    monkeypatch.setattr("runner.vm.host.Image", image)
    monkeypatch.setattr("runner.vm.image.Image", image)
    monkeypatch.setattr("runner.vm.host.check_vm_host", lambda: None)
    return sdk
