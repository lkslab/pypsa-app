"""The bash wrapper script that launches one Snakemake run.

`build_wrapper_script` is the single place the snakemake command line is
assembled. It captures the run's pid and exit code into the control
directory, probes for the logger plugin (installed alongside the wrapper
under `<control_dir>/plugin`) and only turns on `--logger` when the probe
succeeds, so a Snakemake 8 environment or a broken `PYTHONPATH` degrades to a
run without events rather than a failed run. `--rerun-incomplete` is always
appended after the caller's own `snakemake_args`, launcher-owned the same way
`--cache` is, so a cancelled run's `.snakemake/incomplete` markers never
block the next one. With `cache_dir` set, the run gets its own
`--local-storage-prefix` subdirectory (keyed by `job_id`) that the script
removes once snakemake exits, its exit code saved to a variable first so a
later `rm` can never overwrite it, and before the exit-code file is written
(still the script's last write). An `--unlock` invocation runs first,
unconditionally, clearing whatever lock a cancelled or force-killed
predecessor in this same workdir left behind, so it never blocks this run
from starting (`ShellBackend.create` already refuses a second run while a
sibling is still `running`, so this can never race a live one).
"""

from __future__ import annotations

import shlex

from snakedispatch.caching import (
    OUTPUT_CACHE_ENV,
    cache_args,
    output_cache_path,
    storage_prefix_path,
)
from snakedispatch.control import (
    CONSOLE_LOG,
    EVENTS_LOG,
    EXIT_FILE,
    PID_FILE,
    PLUGIN_DIR,
)

PLUGIN_NAME = "pypsa-app"
PLUGIN_MODULE = "snakemake_logger_plugin_pypsa_app"


def build_wrapper_script(
    *,
    pixi_path: str,
    control_dir: str,
    configfile: str | None,
    snakemake_args: list[str],
    job_id: str,
    cache_dir: str | None = None,
) -> str:
    """Build the run's `run.sh` wrapper script.

    `control_dir` and `pixi_path` are expected absolute; every interpolated
    value is `shlex.quote`d, including each `snakemake_args` entry.
    `--rerun-incomplete` is always appended last. `--configfile` takes one or
    more files, so it follows `snakemake_args`: a target placed after it would
    be read as another config file. With `cache_dir`
    unset the output is otherwise byte-identical to a cache-free run. With it
    set, the script creates the shared output-cache subdir and this run's own
    `storage/<job_id>` subdir, exports `SNAKEMAKE_OUTPUT_CACHE` (an env export
    so it also reaches a remote SSH shell, which the launcher's own
    environment never does), inserts the cache flags after the logger args
    (before `snakemake_args` and `--configfile`), and removes the per-job
    storage subdir after
    snakemake exits and before the exit-code file is written (still the
    script's last write). Snakemake's own exit status is saved to a shell
    variable first, so the cleanup's own exit status can never overwrite it.
    """
    pixi = shlex.quote(pixi_path)
    ctl = shlex.quote(control_dir)
    configfile_arg = f" --configfile {shlex.quote(configfile)}" if configfile else ""
    args_part = "".join(f" {shlex.quote(arg)}" for arg in snakemake_args)

    cache_setup = ""
    cache_flags_part = ""
    exit_block = f'echo $? > "$CTL/{EXIT_FILE}"\n'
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
        exit_block = (
            "SNAKEMAKE_EXIT=$?\n"
            f"rm -rf {storage_prefix}\n"
            f'echo "$SNAKEMAKE_EXIT" > "$CTL/{EXIT_FILE}"\n'
        )

    unlock_line = (
        f'{pixi} run snakemake --unlock{configfile_arg} >> "$CTL/{CONSOLE_LOG}" 2>&1'
        " || true"
    )
    snakemake_line = (
        f'{pixi} run snakemake "${{LOGGER_ARGS[@]}}"'
        f"{cache_flags_part}{args_part}{configfile_arg} --rerun-incomplete"
    )
    return f"""\
#!/bin/bash
CTL={ctl}
echo $$ > "$CTL/{PID_FILE}"
export PYTHONPATH="$CTL/{PLUGIN_DIR}${{PYTHONPATH:+:$PYTHONPATH}}"
{cache_setup}LOGGER_ARGS=()
if {pixi} run python -c "import {PLUGIN_MODULE}" >/dev/null 2>&1; then
    LOGGER_ARGS=(
        --logger {PLUGIN_NAME} --logger-{PLUGIN_NAME}-events "$CTL/{EVENTS_LOG}"
    )
fi
{unlock_line}
{snakemake_line} \\
    >> "$CTL/{CONSOLE_LOG}" 2>&1
{exit_block}"""
