"""A fake `pixi` executable for tests that run the wrapper for real."""

from __future__ import annotations

import shlex
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from runner.events import serialize

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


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
    cache_capable: bool = True,
    echo_env: Sequence[str] = (),
    snapshot_python: str | None = None,
    writes: dict[str, str] | None = None,
) -> Path:
    """Write a fake `pixi` executable standing in for the real one in `run.sh`.

    `echo_env` names variables whose `NAME=value` (empty when unset) lines follow the
    `SNAKEMAKE_OUTPUT_CACHE` line in `argv_log`.
    `cache_capable=False` makes the wrapper's capability probe (a `python -c` naming
    `cache_storage_provider`) exit 1.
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
    With `snapshot_python`, `run python -m pypsa_app_snapshot ...` runs that real
    interpreter and `run python -c "...sys.executable..."` prints it, so the
    wrapper's site step works for real.
    `writes` maps workdir-relative paths to text the main snakemake invocation
    writes into the current directory, as a rule's outputs.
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
    log_env = "".join(
        f'\n    echo "{name}=${{{name}:-}}" >> {shlex.quote(str(argv_log))}'
        for name in echo_env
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
    echo "SNAKEMAKE_OUTPUT_CACHE=${{SNAKEMAKE_OUTPUT_CACHE:-}}" >> {shlex.quote(str(argv_log))}{log_env}"""
        if argv_log is not None
        else ":"
    )
    snapshot_branch = (
        f"""case "$*" in
        *sys.executable*) echo {shlex.quote(snapshot_python)}; exit 0 ;;
        "-m pypsa_app_snapshot"*) exec {shlex.quote(snapshot_python)} "$@" ;;
    esac"""
        if snapshot_python is not None
        else ":"
    )
    write_files = (
        "\n".join(
            f"mkdir -p {shlex.quote(str(PurePosixPath(rel).parent))} && "
            f"printf %s {shlex.quote(text)} > {shlex.quote(rel)}"
            for rel, text in (writes or {}).items()
        )
        or ":"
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
    {snapshot_branch}
    if [ "$no_install" = 1 ]; then
        case "$*" in
            *cache_storage_provider*) exit {0 if cache_capable else 1} ;;
        esac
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
{write_files}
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
