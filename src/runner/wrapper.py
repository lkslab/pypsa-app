"""The bash wrapper script that launches one Snakemake run.

`build_wrapper_script` is the single place the snakemake command line is
assembled. It captures the run's pid and exit code into the control
directory, then probes for the logger plugin (installed alongside the wrapper
under `<control_dir>/plugin`) as a hard gate, failing the run with
`REASON_LOGGER_UNAVAILABLE` before snakemake starts. Every `pixi run` here is
`--no-install`. Without an `env_manifest` a default `pixi install` runs before
the probe, failing with `REASON_PIXI_INSTALL_FAILED`.
`--rerun-incomplete` is always appended after the caller's own
`snakemake_args`, runner-owned the same way `--cache` is, so a cancelled run's
`.snakemake/incomplete` markers never block the next one. With `site_tier`
set, the run gets its own
`--local-storage-prefix` subdirectory (keyed by `job_id`) that the script
removes once snakemake exits, its exit code saved to a variable first so a
later `rm` can never overwrite it, and before the exit-code file is written
(still the script's last write). An `--unlock` invocation runs first,
unconditionally, clearing whatever lock a cancelled or force-killed
predecessor in this same workdir left behind, so it never blocks this run
from starting (`ShellBackend.create` already refuses a second run while a
sibling is still `running`, so this can never race a live one). A background
subshell always touches a heartbeat file in the control directory every
`heartbeat_interval` seconds, is stopped right before the exit-code file is
written, and also checks the wrapper's own pid (`$$` inside the subshell, its
parent shell) with `kill -0` each cycle so it exits if the wrapper dies without
taking it down first. Its mtime is what a backend reads as the liveness signal.
"""

from __future__ import annotations

import posixpath
import shlex
import textwrap
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from runner.control import (
    APP_DIR,
    CONSOLE_LOG,
    DELIVERED_FILE,
    EVENTS_LOG,
    EXIT_FILE,
    GIT_FILE,
    HEARTBEAT_FILE,
    PID_FILE,
    PLUGIN_DIR,
    PROPOSAL_FILE,
    PROPOSAL_SCRIPT,
    REASON_FILE,
    SNAPSHOT_DIR,
    STORAGE_PLUGIN_DIR,
    STORE_TOKEN_FILE,
)
from runner.git import hardened_prefix
from runner.sitetier import (
    INDEX_SUBDIR,
    OUTPUT_CACHE_ENV,
    objects_path,
    output_cache_url,
    storage_prefix_path,
    tier_args,
)

if TYPE_CHECKING:
    from runner.models import SiteStore

ENV_LINE = "[pypsa-app] environment {manifest_dir}"
PLUGIN_NAME = "pypsa-app"
# The storage plugin's `token` setting reads this variable.
TOKEN_ENV = "SNAKEMAKE_STORAGE_PYPSA_APP_TOKEN"  # noqa: S105 a variable name
PLUGIN_MODULE = "snakemake_logger_plugin_pypsa_app"
STORAGE_MODULE = "snakemake_storage_plugin_pypsa_app"
# snakemake.storage imported first is a circular import, snakemake.api loads it cleanly.
CAPABILITY_PROBE = (
    "import snakemake.api; from snakemake.storage import StorageRegistry; "
    f"StorageRegistry.cache_storage_provider; import {STORAGE_MODULE}"
)
CACHE_OFF_LINE = (
    "[pypsa-app] output cache off: the workflow's Snakemake cannot bind the cache "
    "to a storage plugin"
)

REASON_LOGGER_UNAVAILABLE = (
    "the pypsa-app Snakemake logger plugin could not be loaded in the workflow "
    "environment; Snakemake 9 or newer on Python 3.12 or newer is required "
    "(see the run log)"
)

REASON_PIXI_INSTALL_FAILED = (
    "pixi install failed for the workflow environment (see the run log)"
)


REASON_MATERIALISE_FAILED = "materialising the project's current version failed"
SNAPSHOT_MODULE = "pypsa_app_snapshot"
# The login node may lack coreutils' `timeout`, delivery then runs unbounded.
PROPOSAL_TIMEOUT = 900


def _site_args(
    site_store: SiteStore, *, site_tier: str, store_host: str, workdir: str, job_id: str
) -> dict[str, str]:
    """The quoted flag strings of the site step's commands, by command."""
    q = shlex.quote
    common = f"--tier {q(site_tier)}"
    token = f'--token-file "$CTL/{STORE_TOKEN_FILE}"'
    project = f"--project {q(site_store.project_id)}"
    return {
        "materialise": " ".join(
            [
                f"--workdir {q(workdir)}",
                common,
                f"--host {q(store_host)}",
                token,
                project,
                *[f"--lazy {q(p)}" for p in site_store.lazy],
            ]
        ),
        "propose": " ".join(
            [
                f"--workdir {q(workdir)}",
                common,
                '--control "$CTL"',
                project,
                f"--run-id {q(job_id)}",
                *[f"--exclude {q(p)}" for p in site_store.exclude],
            ]
        ),
        "deliver": " ".join(
            [
                common,
                '--control "$CTL"',
                f"--host {q(store_host)}",
                token,
                project,
            ]
        ),
    }


def _git_record(workdir: str) -> str:
    """Shell lines writing git.json from the materialised checkout, if it has one.

    The format is `backend._dump_git`'s, and the run's own `.pypsa-app` state does
    not count as dirty. The create-time probe is skipped for a store
    run because the mirror is still empty.
    """
    git = f'{hardened_prefix()} git -C "$GIT_WD"'
    return (
        f"GIT_WD={shlex.quote(workdir)}\n"
        'if [ -e "$GIT_WD/.git" ] '
        f'&& GIT_SHA="$({git} rev-parse HEAD 2>/dev/null)" && [ -n "$GIT_SHA" ]; then\n'
        "    GIT_DIRTY=false\n"
        f'    [ -n "$({git} status --porcelain -- . '
        f"':(exclude){APP_DIR}' 2>/dev/null)\" ] && GIT_DIRTY=true\n"
        '    printf \'{"sha": "%s", "dirty": %s}\' "$GIT_SHA" "$GIT_DIRTY" '
        f'> "$CTL/{GIT_FILE}"\n'
        "fi\n"
    )


def _proposal_body(flags: dict[str, str], ctl: str) -> str:
    """`proposal.sh` below its interpreter line: propose, then deliver, each once."""
    run = f'"$PY" -m {SNAPSHOT_MODULE}'
    log = f'>> "$CTL/{CONSOLE_LOG}" 2>&1'
    return (
        f"CTL={ctl}\n"
        f'export PYTHONPATH="$CTL/{SNAPSHOT_DIR}${{PYTHONPATH:+:$PYTHONPATH}}"\n'
        f'if [ ! -e "$CTL/{PROPOSAL_FILE}" ] '
        f'&& [ ! -e "$CTL/{DELIVERED_FILE}" ]; then\n'
        f"    {run} propose {flags['propose']} {log} || exit 1\n"
        "fi\n"
        f'if [ ! -e "$CTL/{DELIVERED_FILE}" ]; then\n'
        "    LIMIT=()\n"
        "    if command -v timeout >/dev/null 2>&1; then "
        f"LIMIT=(timeout {PROPOSAL_TIMEOUT}); fi\n"
        f'    "${{LIMIT[@]}}" {run} deliver {flags["deliver"]} {log}\n'
        "fi\n"
    )


def build_wrapper_script(  # noqa: PLR0913 keyword-only knobs of one builder
    *,
    pixi_path: str,
    control_dir: str,
    configfile: str | None,
    snakemake_args: list[str],
    job_id: str,
    heartbeat_interval: int,
    site_tier: str | None = None,
    env_manifest: str | None = None,
    store_host: str = "",
    site_store: SiteStore | None = None,
) -> str:
    """Build the run's `run.sh` wrapper script.

    `control_dir` and `pixi_path` are expected absolute; every interpolated
    value is `shlex.quote`d, including each `snakemake_args` entry.
    `--rerun-incomplete` is always appended after them. With `site_tier` set,
    the script first resolves the storage plugin (an importable copy removes the
    shipped one, else the shipped dir joins `PYTHONPATH`), then probes whether
    the workflow's Snakemake can bind the output cache to it. On success it
    creates the tier's `objects` and `index` subdirs and this run's own
    `storage/<job_id>` subdir, exports `SNAKEMAKE_OUTPUT_CACHE` as the plugin
    query (an env export so it also reaches a remote SSH shell, which runner's
    own environment never does), inserts the `tier_args` after the logger args and
    before `--configfile`; otherwise it logs one console line and runs with no
    cache flags. It also puts `--rerun-incomplete` ahead of the caller's args so a
    trailing `-- <targets>` stays last, and removes the per-job storage subdir
    after snakemake exits. Right after the pid line a backgrounded subshell
    loops `touch`ing a heartbeat file every `heartbeat_interval` seconds for as
    long as the wrapper's own pid (`$$` inside the subshell, its parent shell)
    is alive, checked each cycle with `kill -0`, so it exits on its own if the
    wrapper dies without an explicit kill. Its own pid is also recorded, so it
    can be stopped explicitly too. Its stdio goes to /dev/null, so a `sleep`
    orphaned by that kill never holds the caller's pipes open. Both the cache
    cleanup and the heartbeat stop happen after snakemake's own exit status
    is saved to a shell variable first, so neither's own (always successful)
    exit status can ever overwrite it, and both happen before the exit-code
    file is written (still the script's last write).

    With `site_store` the script materialises the project's current version
    after the probe (a failure writes `REASON_MATERIALISE_FAILED` and exits 1)
    and writes `proposal.sh`, which proposes then delivers each once. It runs
    after snakemake, before the heartbeat stops, and the worker re-runs it.

    Without `env_manifest` a plain `pixi install` runs before the plugin probe.
    With it, a pre-installed shared env replaces the install and `ENV_LINE` is
    echoed to the console log. A failed install or probe writes its reason and exits 1.
    """
    pixi = shlex.quote(pixi_path)
    pixi_run = (
        '"${PIXI_RUN[@]}"' if env_manifest is not None else f"{pixi} run --no-install"
    )
    ctl = shlex.quote(control_dir)
    configfile_arg = f" --configfile {shlex.quote(configfile)}" if configfile else ""
    args_part = "".join(f" {shlex.quote(arg)}" for arg in snakemake_args)

    heartbeat_setup = (
        f'( while kill -0 "$$" 2>/dev/null; do touch "$CTL/{HEARTBEAT_FILE}"; '
        f"sleep {heartbeat_interval}; done ) </dev/null >/dev/null 2>&1 &\n"
        "HEARTBEAT_PID=$!\n"
    )
    heartbeat_kill = 'kill "$HEARTBEAT_PID" 2>/dev/null || true\n'

    def fail_and_exit(code: str) -> str:
        return (
            f"{textwrap.indent(heartbeat_kill, '    ')}"
            f'    echo {code} > "$CTL/{EXIT_FILE}"\n'
            f"    exit {code}\n"
        )

    if env_manifest is not None:
        env_line = ENV_LINE.format(manifest_dir=posixpath.dirname(env_manifest))
        setup_block = (
            f"PIXI_RUN=({pixi} run --manifest-path {shlex.quote(env_manifest)} "
            "--no-install)\n"
            f'echo {shlex.quote(env_line)} >> "$CTL/{CONSOLE_LOG}"\n'
        )
    else:
        setup_block = (
            f'if ! {pixi} install >> "$CTL/{CONSOLE_LOG}" 2>&1; then\n'
            f"    printf '%s\\n' {shlex.quote(REASON_PIXI_INSTALL_FAILED)} "
            f'> "$CTL/{REASON_FILE}"\n'
            f"{fail_and_exit('1')}"
            "fi\n"
        )

    probe_block = (
        f'if ! {pixi_run} python -c "import {PLUGIN_MODULE}" '
        f'>> "$CTL/{CONSOLE_LOG}" 2>&1; then\n'
        f"    printf '%s\\n' {shlex.quote(REASON_LOGGER_UNAVAILABLE)} "
        f'> "$CTL/{REASON_FILE}"\n'
        f"{fail_and_exit('1')}"
        "fi\n"
        "CACHE_ARGS=()\n"
        "LOGGER_ARGS=(\n"
        f"    --logger {PLUGIN_NAME} "
        f'--logger-{PLUGIN_NAME}-events "$CTL/{EVENTS_LOG}"\n'
        ")\n"
    )

    site_setup = ""
    site_exit = ""
    if site_store is not None:
        if site_tier is None:
            msg = "site_store needs a site_tier"
            raise ValueError(msg)
        workdir = str(PurePosixPath(control_dir).parents[2])
        site_flags = _site_args(
            site_store,
            site_tier=site_tier,
            store_host=store_host,
            workdir=workdir,
            job_id=job_id,
        )
        run_module = f"python -m {SNAPSHOT_MODULE}"
        site_setup = (
            f'if ! PYTHONPATH="$CTL/{SNAPSHOT_DIR}" {pixi_run} {run_module} '
            f'materialise {site_flags["materialise"]} >> "$CTL/{CONSOLE_LOG}" 2>&1; '
            "then\n"
            f"    printf '%s\\n' {shlex.quote(REASON_MATERIALISE_FAILED)} "
            f'> "$CTL/{REASON_FILE}"\n'
            f"{fail_and_exit('1')}"
            "fi\n" + _git_record(workdir) + f'PROPOSAL_PY="$({pixi_run} python -c '
            f'{shlex.quote("import sys; print(sys.executable)")})"\n'
            f"{{ echo '#!/bin/bash'; printf 'PY=%q\\n' \"$PROPOSAL_PY\"; "
            "cat <<'PROPOSAL_EOF'\n"
            + _proposal_body(site_flags, ctl)
            + "PROPOSAL_EOF\n"
            f'}} > "$CTL/{PROPOSAL_SCRIPT}"\n'
        )
        site_exit = f'bash "$CTL/{PROPOSAL_SCRIPT}" || true\n'

    cache_setup = ""
    cache_args_part = ""
    storage_prefix = None
    if site_tier is not None:
        storage_prefix = shlex.quote(storage_prefix_path(site_tier, job_id))
        objects = shlex.quote(objects_path(site_tier))
        index = shlex.quote(str(PurePosixPath(site_tier) / INDEX_SUBDIR))
        tier_flags = " ".join(shlex.quote(arg) for arg in tier_args(site_tier, job_id))
        cache_args_part = ' "${CACHE_ARGS[@]}"'
        cache_setup = (
            f'if PYTHONPATH="$ORIG_PYTHONPATH" {pixi_run} python -c '
            f'"import {STORAGE_MODULE}" >/dev/null 2>&1; then\n'
            f'    rm -rf "$CTL/{STORAGE_PLUGIN_DIR}"\n'
            "else\n"
            f'    export PYTHONPATH="$CTL/{STORAGE_PLUGIN_DIR}'
            '${PYTHONPATH:+:$PYTHONPATH}"\n'
            "fi\n"
            f"if {pixi_run} python -c {shlex.quote(CAPABILITY_PROBE)} "
            f'>> "$CTL/{CONSOLE_LOG}" 2>&1; then\n'
            f"    mkdir -p {objects} {index} {storage_prefix}\n"
            f"    export {OUTPUT_CACHE_ENV}="
            f"{shlex.quote(output_cache_url(store_host))}\n"
            f'    if [ -f "$CTL/{STORE_TOKEN_FILE}" ]; then\n'
            f'        export {TOKEN_ENV}="$(cat "$CTL/{STORE_TOKEN_FILE}")"\n'
            "    fi\n"
            f"    CACHE_ARGS=({tier_flags})\n"
            f"    LOGGER_ARGS+=(--logger-{PLUGIN_NAME}-cache-root {objects})\n"
            "else\n"
            f"    echo {shlex.quote(CACHE_OFF_LINE)} "
            f'>> "$CTL/{CONSOLE_LOG}"\n'
            "fi\n"
        )

    cleanup_lines = "SNAKEMAKE_EXIT=$?\n"
    if storage_prefix is not None:
        cleanup_lines += f"rm -rf {storage_prefix}\n"
    cleanup_lines += site_exit
    cleanup_lines += heartbeat_kill
    exit_block = f'{cleanup_lines}echo "$SNAKEMAKE_EXIT" > "$CTL/{EXIT_FILE}"\n'

    unlock_line = (
        f"{pixi_run} snakemake --unlock{configfile_arg}"
        f' >> "$CTL/{CONSOLE_LOG}" 2>&1 || true'
    )
    snakemake_line = (
        f'{pixi_run} snakemake "${{LOGGER_ARGS[@]}}"{cache_args_part}'
        f"{configfile_arg} --rerun-incomplete{args_part}"
    )
    return f"""\
#!/bin/bash
CTL={ctl}
echo $$ > "$CTL/{PID_FILE}"
{heartbeat_setup}ORIG_PYTHONPATH="${{PYTHONPATH:-}}"
export PYTHONPATH="$CTL/{PLUGIN_DIR}${{PYTHONPATH:+:$PYTHONPATH}}"
{setup_block}{probe_block}{site_setup}{cache_setup}{unlock_line}
{snakemake_line} \\
    >> "$CTL/{CONSOLE_LOG}" 2>&1
{exit_block}"""
