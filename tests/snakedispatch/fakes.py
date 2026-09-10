"""In-memory `Transport` for tests that need neither a real filesystem nor processes."""

from __future__ import annotations

from snakedispatch.transport import CommandResult, Transport


class FakeTransport(Transport):
    """Records every call instead of touching the outside world.

    `responses` maps a substring of a command to the `CommandResult` `run`
    should return for it; the first match wins. Unmatched commands get a
    successful, empty result.
    """

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.responses: dict[str, CommandResult] = {}
        self.killed: list[tuple[int, int]] = []
        self.alive_pids: set[int] = set()
        self.spawned: list[tuple[str, str]] = []

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches Transport.run's signature
    ) -> CommandResult:
        self.commands.append(cmd)
        for substring, result in self.responses.items():
            if substring in cmd:
                return result
        return CommandResult(exit_status=0, stdout="", stderr="")

    async def spawn_detached(self, script: str, *, cwd: str) -> None:
        self.spawned.append((script, cwd))

    async def write_file(
        self, path: str, content: str, *, executable: bool = False
    ) -> None:
        self.files[path] = content.encode()

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        data = self.files.get(path)
        if data is None:
            return b""
        return data[offset : offset + limit]

    async def file_size(self, path: str) -> int | None:
        data = self.files.get(path)
        return None if data is None else len(data)

    async def kill_group(self, pid: int, signal: int) -> bool:
        """Send `signal` to `pid`'s group; `signal == 0` only probes liveness.

        Matches both real transports: `killpg(pgid, 0)` and `kill -0` report
        liveness without terminating anything, so only a non-zero signal
        removes the pid from `alive_pids`.
        """
        self.killed.append((pid, signal))
        if pid not in self.alive_pids:
            return False
        if signal != 0:
            self.alive_pids.discard(pid)
        return True

    async def remove_tree(self, path: str) -> None:
        prefix = path.rstrip("/") + "/"
        for key in [k for k in self.files if k == path or k.startswith(prefix)]:
            del self.files[key]

    async def cancel_scheduler_jobs(self, workdir: str) -> None:
        self.commands.append(f"scancel:{workdir}")

    async def probe(self) -> bool:
        return True
