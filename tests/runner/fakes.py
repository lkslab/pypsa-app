"""In-memory `Transport` for tests that need neither a real filesystem nor processes."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

from runner.events import serialize
from runner.transport import CommandResult, Transport, VmHealth

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from runner.models import JobCreate


class FakeTransport(Transport):
    """Records every call instead of touching the outside world.

    `responses` maps a substring of a command to the `CommandResult` `run`
    should return for it. The first match wins. Unmatched commands get a
    successful, empty result.

    `now` is the fake's clock, set by tests. `write_file` and `touch` stamp
    `mtimes` with it and `age` reads the difference. `probe_detail` is what
    `probe` reports, `None` for healthy, `staged` records every `stage` and
    `health_report` is what `vm_health` reports.
    """

    def __init__(self) -> None:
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

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        self.spawned.append((script, job_id, workdir, max_duration))

    async def write_file(
        self, path: str, content: str, *, executable: bool = False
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

    async def probe(self) -> str | None:
        return self.probe_detail

    def vm_health(self) -> VmHealth | None:
        return self.health_report


def write_fake_pixi(
    directory: Path,
    *,
    exit_code: int = 0,
    lines: Sequence[str] = (),
    unlock_lines: Sequence[str] = (),
    events: Sequence[object] = (),
    sleep: float = 0.0,
    has_plugin: bool = True,
    argv_log: Path | None = None,
    version: str = "0.81.0",
    install_exit_code: int = 0,
    python_stderr: str | None = None,
    ready_after: int = 0,
) -> Path:
    """Write a fake `pixi` executable standing in for the real one in `run.sh`.

    `--no-install` and `--manifest-path <path>` right after `run`, in either
    order, are accepted and discarded. With a manifest, every `run python` and
    `run snakemake` call logs `MANIFEST=<path>` then `PWD=<cwd>` to `argv_log`
    ahead of its argv.
    `pixi run --no-install python -c "import <module>"` (the wrapper's plugin
    probe) exits 0 when `has_plugin`; otherwise it prints `python_stderr` (when
    given) to stderr and exits 1. A validating `pixi run python ...` (no
    `--no-install`) exits 1 for its first `ready_after` calls, counted in a
    file beside the fake, then 0. Every `run python` call logs its argv to
    `argv_log`, like the snakemake calls. `pixi run snakemake
    --unlock ...` (the wrapper's unlock line) echoes `unlock_lines` to stdout
    (captured by the wrapper into `stdout.log`, same as the main invocation's
    own output) then exits 0 at once, no sleep, no events. When `argv_log` is
    given it still logs its own argv first, ahead of the main invocation's.
    `pixi run snakemake ...` (the main invocation) echoes `lines` to stdout
    (captured by the wrapper into `stdout.log`), appends each of `events` (a schema dataclass,
    serialised as the plugin writes it) to
    whatever path follows a `--logger-*-events` argument (only present when
    the plugin probe succeeded), sleeps `sleep` seconds, then exits
    `exit_code`. When `argv_log` is given, it also writes one line per
    argument it received, followed by a final
    `SNAKEMAKE_OUTPUT_CACHE=<value or empty>` line, to that path.
    `pixi --version` prints `pixi <version>`. `pixi install ...` logs its argv
    (one line, space-joined) to `argv_log` when given, followed by
    `PIXI_CACHE_DIR=<value>` and `INSTALL_PWD=<cwd>` lines when the cache
    variable is set, and exits
    `install_exit_code`.
    """
    echo_lines = "\n".join(f"echo {shlex.quote(line)}" for line in lines) or ":"
    echo_unlock_lines = (
        "\n".join(f"echo {shlex.quote(line)}" for line in unlock_lines) or ":"
    )
    echo_events = (
        "\n".join(
            f'echo {shlex.quote(serialize(event))} >> "$events_path"'
            for event in events
        )
        or ":"
    )
    log_argv = (
        f"""\
if [ -n "$manifest" ]; then
        echo "MANIFEST=$manifest" >> {shlex.quote(str(argv_log))}
        echo "PWD=$PWD" >> {shlex.quote(str(argv_log))}
    fi
    for arg in "$@"; do
        echo "$arg" >> {shlex.quote(str(argv_log))}
    done
    echo "SNAKEMAKE_OUTPUT_CACHE=${{SNAKEMAKE_OUTPUT_CACHE:-}}" >> {shlex.quote(str(argv_log))}"""
        if argv_log is not None
        else ":"
    )
    echo_python_stderr = (
        f"echo {shlex.quote(python_stderr)} >&2" if python_stderr is not None else ":"
    )
    log_install = (
        f"""echo "$*" >> {shlex.quote(str(argv_log))}
    if [ -n "${{PIXI_CACHE_DIR:-}}" ]; then
        echo "PIXI_CACHE_DIR=$PIXI_CACHE_DIR" >> {shlex.quote(str(argv_log))}
        echo "INSTALL_PWD=$PWD" >> {shlex.quote(str(argv_log))}
    fi"""
        if argv_log is not None
        else ":"
    )
    script = f"""\
#!/bin/bash
if [ "$1" = "--version" ]; then
    echo {shlex.quote(f"pixi {version}")}
    exit 0
fi
if [ "$1" = "install" ]; then
    {log_install}
    exit {install_exit_code}
fi
no_install=0
manifest=""
if [ "$1" = "run" ]; then
    shift
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --no-install)
                no_install=1
                shift
                ;;
            --manifest-path)
                manifest="$2"
                shift 2
                ;;
            *)
                break
                ;;
        esac
    done
    set -- run "$@"
fi
cmd="$2"
if [ "$cmd" = "python" ]; then
    shift 2
    {log_argv}
    if [ "$no_install" = 1 ]; then
        {echo_python_stderr}
        exit {0 if has_plugin else 1}
    fi
    count_file={shlex.quote(str(directory / "pixi.ready-count"))}
    count=$(cat "$count_file" 2>/dev/null || echo 0)
    echo $((count + 1)) > "$count_file"
    if [ "$count" -lt {ready_after} ]; then
        exit 1
    fi
    exit 0
fi
if [ "$cmd" = "snakemake" ]; then
    shift 2
    {log_argv}
    if [ "$1" = "--unlock" ]; then
{echo_unlock_lines}
        exit 0
    fi
    events_path=""
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --logger-*-events)
                events_path="$2"
                shift 2
                ;;
            *)
                shift
                ;;
        esac
    done
{echo_lines}
    if [ -n "$events_path" ]; then
{echo_events}
    fi
    sleep {sleep}
    exit {exit_code}
fi
exit 1
"""
    path = directory / "pixi"
    path.write_text(script)
    path.chmod(0o755)
    return path
