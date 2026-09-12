"""The bash wrapper script that launches one Snakemake run.

`build_wrapper_script` is the single place the snakemake command line is
assembled. It captures the run's pid and exit code into the control
directory, probes for the logger plugin (installed alongside the wrapper
under `<control_dir>/plugin`) and only turns on `--logger` when the probe
succeeds, so a Snakemake 8 environment or a broken `PYTHONPATH` degrades to a
run without events rather than a failed run.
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
    cache_dir: str | None = None,
) -> str:
    """Build the run's `run.sh` wrapper script.

    `control_dir` and `pixi_path` are expected absolute; every interpolated
    value is `shlex.quote`d, including each `snakemake_args` entry. With
    `cache_dir` unset the output is byte-identical to a cache-free run. With it
    set, the script creates the two cache subdirs, exports
    `SNAKEMAKE_OUTPUT_CACHE` (an env export so it also reaches a remote SSH
    shell, which the launcher's own environment never does) and inserts the
    cache flags after the logger args. `--configfile` takes one or more
    files, so it comes last, after `snakemake_args`: a target placed after it
    would be read as another config file.
    """
    pixi = shlex.quote(pixi_path)
    ctl = shlex.quote(control_dir)
    configfile_arg = f" --configfile {shlex.quote(configfile)}" if configfile else ""
    args_part = "".join(f" {shlex.quote(arg)}" for arg in snakemake_args)

    cache_setup = ""
    cache_flags_part = ""
    if cache_dir is not None:
        output_cache = shlex.quote(output_cache_path(cache_dir))
        storage_prefix = shlex.quote(storage_prefix_path(cache_dir))
        cache_setup = (
            f"mkdir -p {output_cache} {storage_prefix}\n"
            f"export {OUTPUT_CACHE_ENV}={output_cache}\n"
        )
        cache_flags_part = "".join(
            f" {shlex.quote(arg)}" for arg in cache_args(cache_dir)
        )

    snakemake_line = (
        f'{pixi} run snakemake "${{LOGGER_ARGS[@]}}"'
        f"{cache_flags_part}{args_part}{configfile_arg}"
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
{snakemake_line} \\
    > "$CTL/{CONSOLE_LOG}" 2>&1
echo $? > "$CTL/{EXIT_FILE}"
"""
