"""In-memory `Transport` for tests that need neither a real filesystem nor processes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from runner import control
from runner.transport import CommandResult, Transport, VmHealth

if TYPE_CHECKING:
    from runner.models import JobCreate, UsageSample


class FakeTransport(Transport):
    """Records every call instead of touching the outside world.

    `responses` maps a substring of a command to the `CommandResult` `run`
    should return for it. The first match wins. Unmatched commands get a
    successful, empty result.

    `now` is the fake's clock, set by tests. `write_file` and `touch` stamp
    `mtimes` with it and `age` reads the difference. `probe_detail` is what
    `probe` reports, `None` for healthy, `staged` records every `stage` and
    `health_report` is what `vm_health` reports. `run_cwds` holds each `run`
    call's `cwd`, `start_calls` and `stop_calls` count the lifecycle calls.

    With `live_on_spawn`, `spawn_detached` stands in for the wrapper: it writes
    the run's pid file, touches its heartbeat and marks the job alive, so
    `create` never has to poll.
    """

    def __init__(self, *, live_on_spawn: bool = False) -> None:
        self.live_on_spawn = live_on_spawn
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.responses: dict[str, CommandResult] = {}
        self.alive_jobs: set[str] = set()
        self.terminated: list[tuple[str, bool]] = []
        self.released: list[str] = []
        self.spawned: list[tuple[str, str, str, float | None]] = []
        self.now = 0.0
        self.mtimes: dict[str, float] = {}
        self.probe_detail: str | None = None
        self.staged: list[tuple[str, str, JobCreate]] = []
        self.health_report: VmHealth | None = None
        self.run_cwds: list[str | None] = []
        self.start_calls = 0
        self.stop_calls = 0
        self.usage_samples: list[UsageSample] = []
        self.usage_calls: list[tuple[str, str, bool]] = []

    async def start(self) -> None:
        self.start_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches Transport.run's signature
    ) -> CommandResult:
        self.commands.append(cmd)
        self.run_cwds.append(cwd)
        for substring, result in self.responses.items():
            if substring in cmd:
                return result
        return CommandResult(exit_status=0, stdout="", stderr="")

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        self.spawned.append((script, job_id, workdir, max_duration))
        if self.live_on_spawn:
            run_dir = script.rsplit("/", 1)[0]
            self.files[f"{run_dir}/{control.PID_FILE}"] = b"4242"
            self.touch(f"{run_dir}/{control.HEARTBEAT_FILE}")
            self.alive_jobs.add(job_id)

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        self.files[path] = content.encode()
        self.mtimes[path] = self.now

    def touch(self, path: str) -> None:
        """Create `path` empty when missing and stamp it with `now`."""
        self.files.setdefault(path, b"")
        self.mtimes[path] = self.now

    async def age(self, path: str) -> float | None:
        if path not in self.files:
            return None
        return self.now - self.mtimes.get(path, self.now)

    async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> None:
        self.staged.append((job_id, workdir, spec))

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        data = self.files.get(path)
        if data is None:
            return b""
        return data[offset : offset + limit]

    async def file_size(self, path: str) -> int | None:
        data = self.files.get(path)
        return None if data is None else len(data)

    async def list_dir(self, path: str) -> list[str]:
        prefix = path.rstrip("/") + "/"
        names = {
            key[len(prefix) :].split("/", 1)[0]
            for key in self.files
            if key != path and key.startswith(prefix)
        }
        return sorted(names)

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        return job_id in self.alive_jobs

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        """Record the call. Any termination signal kills the job at once.

        Matches both real transports for the base case. Only a scenario that
        needs a job to resist `SIGTERM` gets its own subclass overriding this.
        """
        self.terminated.append((job_id, force))
        if job_id not in self.alive_jobs:
            return False
        self.alive_jobs.discard(job_id)
        return True

    async def release(self, job_id: str, workdir: str) -> None:
        self.released.append(job_id)

    async def remove_tree(self, path: str) -> None:
        prefix = path.rstrip("/") + "/"
        for key in [k for k in self.files if k == path or k.startswith(prefix)]:
            del self.files[key]

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        """Answer the samples a test scripted in `usage_samples`."""
        self.usage_calls.append((job_id, workdir, final))
        return list(self.usage_samples)

    async def probe(self) -> str | None:
        return self.probe_detail

    def vm_health(self) -> VmHealth | None:
        return self.health_report
