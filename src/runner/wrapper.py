"""The bash wrapper script that launches one Snakemake run.

`build_wrapper_script` is the single place the snakemake command line is
assembled. It captures the run's pid and exit code into the control
directory, then probes for the logger plugin (installed alongside the wrapper
under `<control_dir>/plugin`) as a hard gate, failing the run with
`REASON_LOGGER_UNAVAILABLE` before snakemake starts. Every `pixi run` here is
`--no-install`. Without a `setup_script` (the local backends) a default
`pixi install` runs before the probe, failing with `REASON_PIXI_INSTALL_FAILED`.
`--rerun-incomplete` is always appended after the caller's own
`snakemake_args`, runner-owned the same way `--cache` is, so a cancelled run's
`.snakemake/incomplete` markers never block the next one. With `cache_dir`
set, the run gets its own
`--local-storage-prefix` subdirectory (keyed by `job_id`) that the script
removes once snakemake exits, its exit code saved to a variable first so a
later `rm` can never overwrite it, and before the exit-code file is written
(still the script's last write). An `--unlock` invocation runs first,
unconditionally, clearing whatever lock a cancelled or force-killed
predecessor in this same workdir left behind, so it never blocks this run
from starting (`ShellBackend.create` already refuses a second run while a
sibling is still `running`, so this can never race a live one). With
`heartbeat_interval` set, a background subshell touches a heartbeat file in
the control directory on that period, is stopped right before the exit-code
file is written, and also checks the wrapper's own pid (`$$` inside the
subshell, its parent shell) with `kill -0` each cycle so it exits on its own
if the wrapper dies without taking it down first (a targeted kill, OOM,
SIGINT), rather than touching the file forever. A remote backend with no
live-process check of its own reads that file's mtime as its liveness
signal.
"""

from __future__ import annotations

import shlex
import textwrap

from runner.caching import (
    OUTPUT_CACHE_ENV,
    cache_args,
    output_cache_path,
    storage_prefix_path,
)
from runner.control import (
    CONSOLE_LOG,
    EVENTS_LOG,
    EXIT_FILE,
    HEARTBEAT_FILE,
    PID_FILE,
    PLUGIN_DIR,
    REASON_FILE,
)

PLUGIN_NAME = "pypsa-app"
PLUGIN_MODULE = "snakemake_logger_plugin_pypsa_app"

REASON_LOGGER_UNAVAILABLE = (
    "the pypsa-app Snakemake logger plugin could not be loaded in the workflow "
    "environment; Snakemake 9 or newer on Python 3.12 or newer is required "
    "(see the run log)"
)

REASON_PIXI_INSTALL_FAILED = (
    "pixi install failed for the workflow environment (see the run log)"
)


def build_wrapper_script(  # noqa: PLR0913 keyword-only knobs of one builder
    *,
    pixi_path: str,
    control_dir: str,
    configfile: str | None,
    snakemake_args: list[str],
    job_id: str,
    cache_dir: str | None = None,
    heartbeat_interval: int | None = None,
    setup_script: str | None = None,
    env_manifest: str | None = None,
) -> str:
    """Build the run's `run.sh` wrapper script.

    `control_dir` and `pixi_path` are expected absolute; every interpolated
    value is `shlex.quote`d, including each `snakemake_args` entry.
    `--rerun-incomplete` is always appended after them. With `cache_dir` and
    `heartbeat_interval` both unset the output is byte-identical to a
    cache-free, heartbeat-free run. With `cache_dir` set, the script creates
    the shared output-cache subdir and this run's own `storage/<job_id>`
    subdir, exports `SNAKEMAKE_OUTPUT_CACHE` (an env export so it also
    reaches a remote SSH shell, which runner's own environment never
    does), inserts the cache flags after the logger args and before
    `--configfile`, puts `--rerun-incomplete` ahead of the caller's args so a
    trailing `-- <targets>` stays last, and removes the per-job storage subdir
    after snakemake exits. With `heartbeat_interval` set, right after the pid line a
    backgrounded subshell loops `touch`ing a heartbeat file on that period
    (seconds) for as long as the wrapper's own pid (`$$` inside the subshell,
    its parent shell) is alive, checked each cycle with `kill -0`, so it
    exits on its own if the wrapper dies without an explicit kill. Its own
    pid is also recorded, so it can be stopped explicitly too. Both the cache
    cleanup and the heartbeat stop happen after snakemake's own exit status
    is saved to a shell variable first, so neither's own (always successful)
    exit status can ever overwrite it, and both happen before the exit-code
    file is written (still the script's last write).

    `setup_script` is an optional bash fragment run as a function in the
    workdir before any `pixi` invocation, output going to the console log. On
    failure it writes its reason to `$CTL/reason` and `return`s non-zero, so
    the wrapper still stops the heartbeat and writes the exit-code file. It
    must never call `exit`, which would skip both. Without a `setup_script`
    a default `pixi install` (not `--locked`, so a moved lock re-syncs) runs
    in its place. `env_manifest` (a pre-installed shared env) replaces the
    install block with `pixi run --manifest-path` and excludes `setup_script`,
    raising `ValueError`. The plugin probe follows,
    and a failed install or probe writes its reason file and exits 1.
    """
    if env_manifest is not None and setup_script is not None:
        msg = "env_manifest and setup_script are mutually exclusive"
        raise ValueError(msg)
    pixi = shlex.quote(pixi_path)
    pixi_run = (
        '"${PIXI_RUN[@]}"' if env_manifest is not None else f"{pixi} run --no-install"
    )
    ctl = shlex.quote(control_dir)
    configfile_arg = f" --configfile {shlex.quote(configfile)}" if configfile else ""
    args_part = "".join(f" {shlex.quote(arg)}" for arg in snakemake_args)

    heartbeat_setup = ""
    heartbeat_kill = ""
    if heartbeat_interval is not None:
        heartbeat_setup = (
            f'( while kill -0 "$$" 2>/dev/null; do touch "$CTL/{HEARTBEAT_FILE}"; '
            f"sleep {heartbeat_interval}; done ) &\n"
            "HEARTBEAT_PID=$!\n"
        )
        heartbeat_kill = 'kill "$HEARTBEAT_PID" 2>/dev/null || true\n'

    def fail_and_exit(code: str) -> str:
        return (
            f"{textwrap.indent(heartbeat_kill, '    ')}"
            f'    echo {code} > "$CTL/{EXIT_FILE}"\n'
            f"    exit {code}\n"
        )

    setup_exit = '"$SETUP_EXIT"'
    if env_manifest is not None:
        setup_block = (
            f"PIXI_RUN=({pixi} run --manifest-path {shlex.quote(env_manifest)} "
            "--no-install)\n"
        )
    elif setup_script is not None:
        setup_block = (
            "pypsa_app_setup() {\n"
            f"{textwrap.indent(setup_script.rstrip(chr(10)), '    ')}\n"
            "}\n"
            f'pypsa_app_setup >> "$CTL/{CONSOLE_LOG}" 2>&1\n'
            "SETUP_EXIT=$?\n"
            'if [ "$SETUP_EXIT" -ne 0 ]; then\n'
            f"{fail_and_exit(setup_exit)}"
            "fi\n"
        )
    else:
        setup_block = (
            f'if ! {pixi} install >> "$CTL/{CONSOLE_LOG}" 2>&1; then\n'
            f"    printf '%s\\n' {shlex.quote(REASON_PIXI_INSTALL_FAILED)} "
            f'> "$CTL/{REASON_FILE}"\n'
            f"{fail_and_exit('1')}"
            "fi\n"
        )

    cache_root_arg = (
        f"    --logger-{PLUGIN_NAME}-cache-root "
        f"{shlex.quote(output_cache_path(cache_dir))}\n"
        if cache_dir is not None
        else ""
    )
    probe_block = (
        f'if ! {pixi_run} python -c "import {PLUGIN_MODULE}" '
        f'>> "$CTL/{CONSOLE_LOG}" 2>&1; then\n'
        f"    printf '%s\\n' {shlex.quote(REASON_LOGGER_UNAVAILABLE)} "
        f'> "$CTL/{REASON_FILE}"\n'
        f"{fail_and_exit('1')}"
        "fi\n"
        "LOGGER_ARGS=(\n"
        f"    --logger {PLUGIN_NAME} "
        f'--logger-{PLUGIN_NAME}-events "$CTL/{EVENTS_LOG}"\n'
        f"{cache_root_arg}"
        ")\n"
    )

    cache_setup = ""
    cache_flags_part = ""
    storage_prefix = None
    if cache_dir is not None:
        output_cache = shlex.quote(output_cache_path(cache_dir))
        storage_prefix = shlex.quote(storage_prefix_path(cache_dir, job_id))
        cache_setup = (
            f"mkdir -p {output_cache} {storage_prefix}\n"
            f"export {OUTPUT_CACHE_ENV}={output_cache}\n"
        )
        cache_flags_part = "".join(
            f" {shlex.quote(arg)}" for arg in cache_args(cache_dir, job_id)
        )

    if cache_dir is None and heartbeat_interval is None:
        exit_block = f'echo $? > "$CTL/{EXIT_FILE}"\n'
    else:
        cleanup_lines = "SNAKEMAKE_EXIT=$?\n"
        if storage_prefix is not None:
            cleanup_lines += f"rm -rf {storage_prefix}\n"
        cleanup_lines += heartbeat_kill
        exit_block = f'{cleanup_lines}echo "$SNAKEMAKE_EXIT" > "$CTL/{EXIT_FILE}"\n'

    unlock_line = (
        f"{pixi_run} snakemake --unlock{configfile_arg}"
        f' >> "$CTL/{CONSOLE_LOG}" 2>&1 || true'
    )
    snakemake_line = (
        f'{pixi_run} snakemake "${{LOGGER_ARGS[@]}}"'
        f"{cache_flags_part}{configfile_arg} --rerun-incomplete{args_part}"
    )
    return f"""\
#!/bin/bash
CTL={ctl}
echo $$ > "$CTL/{PID_FILE}"
{heartbeat_setup}export PYTHONPATH="$CTL/{PLUGIN_DIR}${{PYTHONPATH:+:$PYTHONPATH}}"
{setup_block}{probe_block}{cache_setup}{unlock_line}
{snakemake_line} \\
    >> "$CTL/{CONSOLE_LOG}" 2>&1
{exit_block}"""
