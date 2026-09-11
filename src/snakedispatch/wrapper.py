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
) -> str:
    """Build the run's `run.sh` wrapper script.

    `control_dir` and `pixi_path` are expected absolute. Every interpolated
    value is `shlex.quote`d, including each entry of `snakemake_args`.
    `--configfile` takes one or more files, so it follows the args: a target
    placed after it would be read as another config file.
    """
    pixi = shlex.quote(pixi_path)
    ctl = shlex.quote(control_dir)
    configfile_arg = f" --configfile {shlex.quote(configfile)}" if configfile else ""
    args_part = "".join(f" {shlex.quote(arg)}" for arg in snakemake_args)
    return f"""\
#!/bin/bash
CTL={ctl}
echo $$ > "$CTL/{PID_FILE}"
export PYTHONPATH="$CTL/{PLUGIN_DIR}${{PYTHONPATH:+:$PYTHONPATH}}"
LOGGER_ARGS=()
if {pixi} run python -c "import {PLUGIN_MODULE}" >/dev/null 2>&1; then
    LOGGER_ARGS=(
        --logger {PLUGIN_NAME} --logger-{PLUGIN_NAME}-events "$CTL/{EVENTS_LOG}"
    )
fi
{pixi} run snakemake "${{LOGGER_ARGS[@]}}"{args_part}{configfile_arg} \\
    > "$CTL/{CONSOLE_LOG}" 2>&1
echo $? > "$CTL/{EXIT_FILE}"
"""
