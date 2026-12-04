from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from pathlib import Path

import pytest

from runner.models import SiteStore
from runner.wrapper import (
    ENV_LINE,
    PLUGIN_MODULE,
    PLUGIN_NAME,
    REASON_LOGGER_UNAVAILABLE,
    REASON_MATERIALISE_FAILED,
    REASON_PIXI_INSTALL_FAILED,
    build_wrapper_script,
)
from tests.support.pixi import write_fake_pixi
from tests.support.procs import group_alive
from tests.support.waiting import wait_for


def test_logger_unavailable_reason_names_the_python_floor() -> None:
    assert "Python 3.12" in REASON_LOGGER_UNAVAILABLE


class TestBuildWrapperScript:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
            "job_id": "job-1",
            "heartbeat_interval": 5,
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def test_captures_pid(self):
        script = self._build()
        assert 'echo $$ > "$CTL/pid"' in script

    def test_captures_exit_code(self):
        script = self._build()
        assert 'echo "$SNAKEMAKE_EXIT" > "$CTL/exitcode"' in script

    def test_exports_pythonpath_for_the_plugin(self):
        script = self._build()
        assert 'export PYTHONPATH="$CTL/plugin${PYTHONPATH:+:$PYTHONPATH}"' in script

    def test_probes_for_the_plugin_module(self):
        script = self._build()
        assert f"import {PLUGIN_MODULE}" in script

    def test_sets_logger_flags_matching_the_plugin_name(self):
        script = self._build()
        assert f"--logger {PLUGIN_NAME}" in script
        assert f'--logger-{PLUGIN_NAME}-events "$CTL/events.jsonl"' in script

    def test_logger_args_is_a_bash_array(self):
        script = self._build()
        assert "LOGGER_ARGS=()" not in script
        assert "LOGGER_ARGS=(\n" in script
        assert (
            '--logger pypsa-app --logger-pypsa-app-events "$CTL/events.jsonl"' in script
        )

    def test_logger_args_expanded_as_a_quoted_array(self):
        script = self._build()
        assert '"${LOGGER_ARGS[@]}"' in script
        # Never expanded as a bare/unquoted variable, which would word-split
        # a control dir or events path containing a space.
        assert "$LOGGER_ARGS " not in script
        assert " $LOGGER_ARGS" not in script

    def test_configfile_omitted_when_not_set(self):
        script = self._build(configfile=None)
        assert "--configfile" not in script

    def test_configfile_included_when_set(self):
        script = self._build(configfile="config/test/config.yaml")
        assert "--configfile config/test/config.yaml" in script

    def test_snakemake_args_are_quoted(self):
        script = self._build(snakemake_args=["--cores", "4", "an arg with spaces"])
        assert "--cores 4 'an arg with spaces'" in script

    def test_rerun_incomplete_precedes_the_caller_args(self):
        script = self._build(snakemake_args=["--cores", "4", "--", "all"])
        assert "--rerun-incomplete --cores 4 -- all" in script
        assert script.count("--rerun-incomplete") == 1

    def test_rerun_incomplete_present_with_no_caller_args(self):
        script = self._build(snakemake_args=[])
        assert '"${LOGGER_ARGS[@]}" --rerun-incomplete' in script

    def test_pixi_path_is_quoted(self):
        script = self._build(pixi_path="/opt/with space/pixi")
        assert "'/opt/with space/pixi' run" in script

    def test_control_dir_is_quoted(self):
        script = self._build(control_dir="/work/with space/.pypsa-app/runs/job-1")
        assert "CTL='/work/with space/.pypsa-app/runs/job-1'" in script

    def test_events_path_survives_a_control_dir_with_a_space(self):
        script = self._build(control_dir="/work/with space/.pypsa-app/runs/job-1")
        # $CTL is only ever referenced inside double quotes and only ever
        # expanded through the quoted array, so a space in the control dir
        # can never cause word-splitting of the events path.
        assert '--logger-pypsa-app-events "$CTL/events.jsonl"' in script
        assert '"${LOGGER_ARGS[@]}"' in script

    def test_stdout_redirected_to_console_log(self):
        script = self._build()
        assert '>> "$CTL/stdout.log" 2>&1' in script

    def test_console_log_is_never_truncated(self):
        # The unlock invocation runs first and appends its own output to the
        # console log. If the main invocation truncated it (`>` instead of
        # `>>`), the app's byte-offset tailing would corrupt the stream. A
        # single, non-appending `>` redirect to the console log would match
        # here (an `>>` doesn't, since the lookbehind excludes a `>`
        # immediately before it).
        script = self._build()
        assert re.search(r'(?<!>)> "\$CTL/stdout\.log"', script) is None
        assert script.count('>> "$CTL/stdout.log" 2>&1') == 4

    def test_starts_with_shebang(self):
        script = self._build()
        assert script.startswith("#!/bin/bash\n")

    def test_probe_is_no_install_and_appends_to_the_console_log(self):
        script = self._build()
        probe = next(line for line in script.splitlines() if "import " in line)
        assert "run --no-install python -c" in probe
        assert '>> "$CTL/stdout.log" 2>&1' in probe
        assert "/dev/null" not in probe

    def test_probe_failure_writes_reason_then_exitcode_then_exits(self):
        script = self._build()
        block = script[
            script.rindex("if ! ", 0, script.index("import ")) : script.index(
                "LOGGER_ARGS=("
            )
        ]
        reason_at = block.index(f"'{REASON_LOGGER_UNAVAILABLE}' > \"$CTL/reason\"")
        exit_code_at = block.index('echo 1 > "$CTL/exitcode"')
        exit_at = block.index("exit 1")
        assert reason_at < exit_code_at < exit_at

    def test_probe_gates_everything_after_it(self):
        script = self._build(site_tier="/data/cache")
        gate = script.index("import snakemake_logger_plugin_pypsa_app")
        assert gate < script.index("mkdir -p")
        assert gate < script.index("--unlock")
        assert gate < script.index('"${LOGGER_ARGS[@]}"')

    def test_probe_failure_kills_the_heartbeat(self):
        script = self._build()
        block = script[
            script.rindex("if ! ", 0, script.index("import ")) : script.index(
                "LOGGER_ARGS=("
            )
        ]
        assert 'kill "$HEARTBEAT_PID" 2>/dev/null || true' in block

    def test_unlock_and_main_lines_are_no_install(self):
        script = self._build()
        assert "run --no-install snakemake --unlock" in script
        assert 'run --no-install snakemake "${LOGGER_ARGS[@]}"' in script
        assert script.count("run snakemake") == 0

    def test_default_install_step_runs_before_the_probe(self):
        script = self._build()
        install = '/opt/pixi install >> "$CTL/stdout.log" 2>&1'
        assert install in script
        assert "--locked" not in script
        assert script.index(install) < script.index(f"import {PLUGIN_MODULE}")
        assert script.index("export PYTHONPATH") < script.index(install)

    def test_install_failure_at_runtime_fails_before_the_probe(
        self, tmp_path: Path
    ) -> None:
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        pixi = write_fake_pixi(
            pixi_home, install_exit_code=1, argv_log=tmp_path / "argv.log"
        )
        script = build_wrapper_script(
            pixi_path=str(pixi),
            control_dir=str(control_dir),
            configfile=None,
            snakemake_args=[],
            job_id="job-1",
            heartbeat_interval=1,
        )
        script_path = control_dir / "run.sh"
        script_path.write_text(script)
        script_path.chmod(0o755)

        subprocess.run([str(script_path)], cwd=tmp_path, check=False, timeout=30)

        assert (control_dir / "exitcode").read_text().strip() == "1"
        assert (control_dir / "reason").read_text().strip() == (
            REASON_PIXI_INSTALL_FAILED
        )
        argv = (tmp_path / "argv.log").read_text()
        assert "install" in argv
        assert "import" not in argv
        assert "--unlock" not in argv
        assert "--rerun-incomplete" not in argv

    def test_available_plugin_reaches_the_main_call_with_the_cache_root_flag(
        self, tmp_path: Path
    ) -> None:
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_home, has_plugin=True, argv_log=argv_log)
        script = build_wrapper_script(
            pixi_path=str(pixi),
            control_dir=str(control_dir),
            configfile=None,
            snakemake_args=[],
            job_id="job-1",
            heartbeat_interval=1,
            site_tier=str(tmp_path / "cache"),
        )
        script_path = control_dir / "run.sh"
        script_path.write_text(script)
        script_path.chmod(0o755)

        subprocess.run([str(script_path)], cwd=tmp_path, check=False, timeout=30)

        argv = argv_log.read_text().splitlines()
        assert f"import {PLUGIN_MODULE}" in argv
        assert argv.index("--logger-pypsa-app-cache-root") < argv.index(
            "--rerun-incomplete"
        )
        assert argv[argv.index("--logger-pypsa-app-cache-root") + 1] == str(
            tmp_path / "cache" / "objects"
        )

    def test_probe_failure_at_runtime_fails_fast_with_the_reason(
        self, tmp_path: Path
    ) -> None:
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        pixi = write_fake_pixi(
            pixi_home,
            has_plugin=False,
            python_stderr="pixi panicked: dist-info missing",
            argv_log=tmp_path / "argv.log",
        )
        script = build_wrapper_script(
            pixi_path=str(pixi),
            control_dir=str(control_dir),
            configfile=None,
            snakemake_args=[],
            job_id="job-1",
            heartbeat_interval=1,
        )
        script_path = control_dir / "run.sh"
        script_path.write_text(script)
        script_path.chmod(0o755)

        subprocess.run([str(script_path)], cwd=tmp_path, check=False, timeout=30)

        assert (
            "pixi panicked: dist-info missing"
            in (control_dir / "stdout.log").read_text()
        )
        assert (control_dir / "exitcode").read_text().strip() == "1"
        assert (control_dir / "reason").read_text().strip() == (
            REASON_LOGGER_UNAVAILABLE
        )
        assert not (control_dir / "events.jsonl").exists()
        # Only the probe ran: no unlock, no main call.
        argv = (tmp_path / "argv.log").read_text()
        assert "--unlock" not in argv
        assert "--rerun-incomplete" not in argv

    def test_no_cache_flags_or_env_when_site_tier_unset(self):
        script = self._build()
        assert "--cache" not in script
        assert "SNAKEMAKE_OUTPUT_CACHE" not in script

    def test_no_rm_rf_when_site_tier_unset(self):
        script = self._build()
        assert "rm -rf" not in script

    def test_unlock_runs_before_the_main_invocation(self):
        script = self._build()
        unlock_index = script.index("--unlock")
        main_index = script.index('"${LOGGER_ARGS[@]}" --rerun-incomplete')
        assert unlock_index < main_index

    def test_unlock_is_best_effort_and_appends_to_the_console_log(self):
        script = self._build()
        assert '--unlock >> "$CTL/stdout.log" 2>&1 || true' in script

    def test_unlock_includes_configfile_when_set(self):
        script = self._build(configfile="config/test/config.yaml")
        assert "--unlock --configfile config/test/config.yaml" in script

    def test_unlock_carries_no_logger_or_cache_or_snakemake_args(self):
        script = self._build(snakemake_args=["--cores", "4"])
        unlock_line = next(line for line in script.splitlines() if "--unlock" in line)
        assert "LOGGER_ARGS" not in unlock_line
        assert "--cores" not in unlock_line
        assert "--rerun-incomplete" not in unlock_line


class TestBuildWrapperScriptWithCache:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
            "job_id": "job-1",
            "site_tier": "/data/cache",
            "heartbeat_interval": 5,
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def test_mkdir_creates_objects_index_and_the_per_job_storage_dir(self):
        script = self._build()
        assert (
            "mkdir -p /data/cache/objects /data/cache/index /data/cache/storage/job-1"
            in script
        )

    def test_exports_the_cache_query(self):
        script = self._build()
        assert "export SNAKEMAKE_OUTPUT_CACHE=pypsa-app://" in script
        assert "output-cache" not in script

    def test_exports_the_host_in_the_cache_query(self):
        script = self._build(store_host="app.example:8080")
        assert "export SNAKEMAKE_OUTPUT_CACHE=pypsa-app://app.example:8080\n" in script

    def test_exports_the_token_from_the_control_file_not_argv(self):
        script = self._build()
        assert (
            'export SNAKEMAKE_STORAGE_PYPSA_APP_TOKEN="$(cat "$CTL/store-token")"'
            in script
        )
        assert "--storage-pypsa-app-token" not in script

    def test_storage_prefix_is_scoped_to_the_job_id(self):
        script = self._build(job_id="job-2")
        assert "/data/cache/storage/job-2" in script
        assert "/data/cache/storage/job-1" not in script

    def test_tier_flags_are_set_and_placed_before_configfile(self):
        script = self._build(configfile="config/test/config.yaml")
        assert (
            "CACHE_ARGS=(--cache --local-storage-prefix /data/cache/storage/job-1 "
            "--storage-pypsa-app-root /data/cache)" in script
        )
        assert (
            '"${LOGGER_ARGS[@]}" "${CACHE_ARGS[@]}" --configfile config/test/config.yaml'
            in script
        )

    def test_probes_the_capability_and_the_installed_plugin(self):
        script = self._build()
        assert (
            "import snakemake.api; from snakemake.storage import StorageRegistry; "
            "StorageRegistry.cache_storage_provider; "
            "import snakemake_storage_plugin_pypsa_app" in script
        )
        assert (
            'PYTHONPATH="$ORIG_PYTHONPATH" "${PIXI_RUN[@]}"' in script
            or 'PYTHONPATH="$ORIG_PYTHONPATH" /opt/pixi run --no-install python -c '
            '"import snakemake_storage_plugin_pypsa_app"'
            in script
        )

    def test_capability_probe_output_goes_to_the_console_log(self):
        script = self._build()
        probe = next(line for line in script.splitlines() if "StorageRegistry" in line)
        assert probe.endswith('>> "$CTL/stdout.log" 2>&1; then')

    def test_installed_plugin_removes_the_shipped_dir_else_prepends_it(self):
        script = self._build()
        assert 'rm -rf "$CTL/storage-plugin"' in script
        assert (
            'export PYTHONPATH="$CTL/storage-plugin${PYTHONPATH:+:$PYTHONPATH}"'
            in script
        )
        assert script.index('rm -rf "$CTL/storage-plugin"') < script.index(
            'export PYTHONPATH="$CTL/storage-plugin'
        )

    def test_without_site_tier_there_is_no_storage_plugin_handling(self):
        script = self._build(site_tier=None)
        assert "storage-plugin" not in script
        assert "CACHE_ARGS" not in script.replace("CACHE_ARGS=()", "")

    def test_site_tier_with_a_space_is_quoted_everywhere_it_appears(self):
        script = self._build(site_tier="/data/with space/cache")
        assert (
            "mkdir -p '/data/with space/cache/objects' "
            "'/data/with space/cache/index' "
            "'/data/with space/cache/storage/job-1'" in script
        )
        assert "--local-storage-prefix '/data/with space/cache/storage/job-1'" in script
        assert "--storage-pypsa-app-root '/data/with space/cache'" in script

    def test_cache_root_flag_carries_the_quoted_objects_path(self):
        script = self._build(site_tier="/data/with space/cache")
        assert (
            "LOGGER_ARGS+=(--logger-pypsa-app-cache-root "
            "'/data/with space/cache/objects')" in script
        )

    def test_removes_the_storage_prefix_after_snakemake_exits(self):
        script = self._build()
        assert "rm -rf /data/cache/storage/job-1" in script

    def test_rerun_incomplete_precedes_the_caller_args_with_cache(self):
        script = self._build(snakemake_args=["--cores", "4"])
        assert "--rerun-incomplete --cores 4" in script
        assert script.count("--rerun-incomplete") == 1

    def test_storage_prefix_removed_before_the_exit_file_is_written(self):
        script = self._build()
        rm_index = script.index("rm -rf /data/cache/storage/job-1")
        exit_index = script.rindex('> "$CTL/exitcode"')
        assert rm_index < exit_index

    def test_exit_file_write_is_the_last_line(self):
        script = self._build()
        assert (
            script.rstrip("\n").splitlines()[-1]
            == 'echo "$SNAKEMAKE_EXIT" > "$CTL/exitcode"'
        )

    def test_reported_exit_code_is_snakemakes_not_rms(self):
        # The exit status is captured into a variable right after snakemake
        # exits, before `rm -rf` runs, so a later `rm` exit status (almost
        # always 0) can never overwrite a nonzero snakemake exit code.
        script = self._build()
        capture_index = script.index("SNAKEMAKE_EXIT=$?")
        rm_index = script.index("rm -rf /data/cache/storage/job-1")
        assert capture_index < rm_index


class TestCacheCapabilityRunsThroughBash:
    def _run(self, tmp_path: Path, *, cache_capable: bool) -> tuple[Path, list[str]]:
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        (control_dir / "storage-plugin").mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(
            pixi_home, argv_log=argv_log, cache_capable=cache_capable
        )
        site_tier = tmp_path / "cache"
        script_path = control_dir / "run.sh"
        script_path.write_text(
            build_wrapper_script(
                pixi_path=str(pixi),
                control_dir=str(control_dir),
                configfile=None,
                snakemake_args=[],
                job_id="job-1",
                heartbeat_interval=1,
                site_tier=str(site_tier),
            )
        )
        script_path.chmod(0o755)
        subprocess.run([str(script_path)], cwd=tmp_path, check=True, timeout=30)
        return control_dir, argv_log.read_text().splitlines()

    def test_capable_snakemake_gets_the_tier_flags(self, tmp_path: Path) -> None:
        control_dir, argv = self._run(tmp_path, cache_capable=True)
        assert "--storage-pypsa-app-root" in argv
        assert "--logger-pypsa-app-cache-root" in argv
        assert argv[-1] == "SNAKEMAKE_OUTPUT_CACHE=pypsa-app://"
        assert (tmp_path / "cache" / "objects").is_dir()
        assert (tmp_path / "cache" / "index").is_dir()
        assert "output cache off" not in (control_dir / "stdout.log").read_text()

    def test_incapable_snakemake_runs_without_cache_flags_and_logs_one_line(
        self, tmp_path: Path
    ) -> None:
        control_dir, argv = self._run(tmp_path, cache_capable=False)
        main = argv[argv.index("--logger") :]
        for flag in ("--cache", "--local-storage-prefix", "--storage-pypsa-app-root"):
            assert flag not in main
        assert "--logger-pypsa-app-cache-root" not in main
        assert argv[-1] == "SNAKEMAKE_OUTPUT_CACHE="
        assert not (tmp_path / "cache" / "output-cache").exists()
        console = (control_dir / "stdout.log").read_text()
        assert console.count("[pypsa-app] output cache off") == 1
        assert (
            "[pypsa-app] output cache off: the workflow's Snakemake cannot bind "
            "the cache to a storage plugin" in console
        )

    def test_installed_plugin_removes_the_shipped_dir(self, tmp_path: Path) -> None:
        control_dir, _ = self._run(tmp_path, cache_capable=True)
        assert not (control_dir / "storage-plugin").exists()


class TestBuildWrapperScriptWithHeartbeat:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
            "job_id": "job-1",
            "heartbeat_interval": 5,
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    @pytest.mark.parametrize(
        "site_tier", [None, "/data/cache"], ids=["no-cache", "cache"]
    )
    def test_heartbeat_loop_is_always_written(self, site_tier):
        script = self._build(site_tier=site_tier)
        assert "HEARTBEAT_PID=$!" in script
        assert script.index("HEARTBEAT_PID=$!") < script.index("snakemake")

    @pytest.mark.parametrize(
        "site_tier", [None, "/data/cache"], ids=["no-cache", "cache"]
    )
    def test_loop_killed_before_the_exit_file_with_and_without_cache(self, site_tier):
        script = self._build(site_tier=site_tier)
        assert script.index("SNAKEMAKE_EXIT=$?") < script.rindex(
            'kill "$HEARTBEAT_PID"'
        )
        assert script.rindex('kill "$HEARTBEAT_PID"') < script.rindex(
            '> "$CTL/exitcode"'
        )

    def test_interval_lands_in_the_sleep(self):
        assert "sleep 7; done" in self._build(heartbeat_interval=7)

    def test_touch_loop_present_with_interval_set(self):
        script = self._build(heartbeat_interval=5)
        assert (
            'while kill -0 "$$" 2>/dev/null; do touch "$CTL/heartbeat"; sleep 5; done'
            in script
        )

    def test_touch_loop_condition_checks_the_wrappers_own_pid(self):
        # `$$` inside the subshell is the parent shell's pid (the wrapper
        # itself, not the subshell), so the loop stops on its own once the
        # wrapper dies even without an explicit kill (a targeted kill, OOM,
        # SIGINT of just the wrapper process).
        script = self._build()
        assert 'while kill -0 "$$" 2>/dev/null; do' in script

    def test_touch_loop_backgrounded_and_pid_recorded(self):
        script = self._build()
        assert (
            '( while kill -0 "$$" 2>/dev/null; do touch "$CTL/heartbeat"; '
            "sleep 5; done ) </dev/null >/dev/null 2>&1 &\nHEARTBEAT_PID=$!\n" in script
        )

    def test_touch_loop_starts_right_after_the_pid_line(self):
        script = self._build()
        lines = script.splitlines()
        pid_index = lines.index('echo $$ > "$CTL/pid"')
        assert lines[pid_index + 1] == (
            '( while kill -0 "$$" 2>/dev/null; do touch "$CTL/heartbeat"; '
            "sleep 5; done ) </dev/null >/dev/null 2>&1 &"
        )
        assert lines[pid_index + 2] == "HEARTBEAT_PID=$!"

    def test_heartbeat_loop_killed_before_the_exit_file_is_written(self):
        script = self._build()
        kill_index = script.rindex('kill "$HEARTBEAT_PID"')
        exit_index = script.rindex('> "$CTL/exitcode"')
        assert kill_index < exit_index

    def test_kill_is_best_effort(self):
        script = self._build()
        assert 'kill "$HEARTBEAT_PID" 2>/dev/null || true' in script

    def test_exit_code_still_snakemakes_not_kills(self):
        # The heartbeat loop's kill runs after snakemake's own exit status is
        # captured into a variable, so `kill`'s own (always successful) exit
        # status can never overwrite a nonzero snakemake exit code.
        script = self._build()
        capture_index = script.index("SNAKEMAKE_EXIT=$?")
        kill_index = script.rindex('kill "$HEARTBEAT_PID"')
        assert capture_index < kill_index

    def test_exit_file_write_is_still_the_last_line(self):
        script = self._build()
        assert (
            script.rstrip("\n").splitlines()[-1]
            == 'echo "$SNAKEMAKE_EXIT" > "$CTL/exitcode"'
        )

    def test_combined_with_cache_kills_after_the_rm(self):
        script = self._build(site_tier="/data/cache")
        rm_index = script.index("rm -rf /data/cache/storage/job-1")
        kill_index = script.rindex('kill "$HEARTBEAT_PID"')
        exit_index = script.rindex('> "$CTL/exitcode"')
        assert rm_index < kill_index < exit_index

    def test_real_run_touches_a_heartbeat_file_whose_mtime_advances(
        self, tmp_path: Path
    ) -> None:
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        pixi = write_fake_pixi(pixi_home, sleep=2)
        script = build_wrapper_script(
            pixi_path=str(pixi),
            control_dir=str(control_dir),
            configfile=None,
            snakemake_args=[],
            job_id="job-1",
            heartbeat_interval=1,
        )
        script_path = control_dir / "run.sh"
        script_path.write_text(script)
        script_path.chmod(0o755)

        proc = subprocess.Popen([str(script_path)], start_new_session=True)
        try:
            pid_path = control_dir / "pid"
            wait_for(
                lambda: pid_path.read_text().strip() if pid_path.exists() else None,
                timeout=15,
                interval=0.05,
                message="pid file never appeared",
            )
            pid = int(pid_path.read_text().strip())
            pgid = os.getpgid(pid)

            heartbeat_path = control_dir / "heartbeat"
            wait_for(
                lambda: heartbeat_path.exists() or None,
                timeout=15,
                interval=0.05,
                message="heartbeat file never appeared",
            )
            first_mtime = heartbeat_path.stat().st_mtime_ns

            second_mtime = wait_for(
                lambda: (
                    mtime
                    if (mtime := heartbeat_path.stat().st_mtime_ns) != first_mtime
                    else None
                ),
                timeout=5,
                message="heartbeat mtime never advanced",
            )
            assert second_mtime > first_mtime, "heartbeat mtime never advanced"

            proc.wait(timeout=10)
            assert (control_dir / "exitcode").read_text().strip() == "0"

            # The heartbeat subshell is killed right before the exit-code
            # file is written, so no *new* touch happens once the script has
            # exited (the exact instant its last `sleep` child, orphaned by
            # the kill, itself exits is not guaranteed, only bounded by
            # `heartbeat_interval`).
            mtime_at_exit = heartbeat_path.stat().st_mtime_ns
            time.sleep(2)  # the quiet window is the assertion, two heartbeat intervals
            assert heartbeat_path.stat().st_mtime_ns == mtime_at_exit

            # The heartbeat subshell shares the wrapper's process group and
            # is killed right before the exit-code file is written, so the
            # group should end up with no live process at all, within a
            # bound of one heartbeat interval.
            wait_for(
                lambda: (not group_alive(pgid)) or None,
                timeout=5,
                message="a heartbeat process outlived the script",
            )
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


class TestEnvManifest:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
            "job_id": "job-1",
            "heartbeat_interval": 5,
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def _run(self, tmp_path: Path, manifest: str) -> list[str]:
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        workdir = tmp_path / "work"
        workdir.mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_home, argv_log=argv_log)
        script = build_wrapper_script(
            pixi_path=str(pixi),
            control_dir=str(control_dir),
            configfile=None,
            snakemake_args=[],
            job_id="job-1",
            heartbeat_interval=1,
            env_manifest=manifest,
        )
        script_path = control_dir / "run.sh"
        script_path.write_text(script)
        script_path.chmod(0o755)
        subprocess.run([str(script_path)], cwd=workdir, check=False, timeout=30)
        return argv_log.read_text().splitlines()

    def test_every_run_call_carries_the_manifest_in_the_workdir(
        self, tmp_path: Path
    ) -> None:
        manifest = str(tmp_path / "envs" / "abc" / "pixi.toml")
        lines = self._run(tmp_path, manifest)
        workdir = str((tmp_path / "work").resolve())
        # probe, unlock and snakemake
        assert lines.count(f"MANIFEST={manifest}") == 3
        pwds = [line for line in lines if line.startswith("PWD=")]
        assert len(pwds) == 3
        assert {os.path.realpath(p[4:]) for p in pwds} == {workdir}
        assert not any(line.startswith("install") for line in lines)

    def test_manifest_with_a_space_is_quoted_and_reaches_pixi_whole(
        self, tmp_path: Path
    ) -> None:
        manifest = str(tmp_path / "my envs" / "pixi.toml")
        assert "'" in self._build(env_manifest=manifest)
        lines = self._run(tmp_path, manifest)
        assert f"MANIFEST={manifest}" in lines

    def test_script_defines_pixi_run_once_and_has_no_install(self):
        script = self._build(env_manifest="/envs/abc/pixi.toml")
        assert (
            "PIXI_RUN=(/opt/pixi run --manifest-path /envs/abc/pixi.toml --no-install)\n"
            in script
        )
        assert script.count("PIXI_RUN=(") == 1
        assert script.count('"${PIXI_RUN[@]}"') == 3
        assert "install\n" not in script.replace("--no-install)", "")
        assert "/opt/pixi install" not in script

    def test_without_a_manifest_the_script_is_unchanged(self):
        assert "PIXI_RUN" not in self._build()

    def test_manifest_echoes_the_env_line_right_after_pixi_run(self):
        script = self._build(env_manifest="/envs/abc/pixi.toml")
        line = (
            f"echo '{ENV_LINE.format(manifest_dir='/envs/abc')}' "
            '>> "$CTL/stdout.log"\n'
        )
        assert line in script
        assert script.index("PIXI_RUN=(") < script.index(line)
        assert script.index(line) < script.index("python -c")

    def test_without_a_manifest_there_is_no_env_line(self):
        assert "environment /" not in self._build()

    def test_no_setup_function_anywhere(self):
        assert "pypsa_app_setup" not in self._build()
        assert "pypsa_app_setup" not in self._build(env_manifest="/m/pixi.toml")


GOLDEN = Path(__file__).parent / "golden"
SITE_KWARGS = {
    "pixi_path": "/opt/pixi",
    "control_dir": "/work/p/.pypsa-app/runs/job-1",
    "configfile": "cfg.yaml",
    "snakemake_args": ["--cores", "2"],
    "job_id": "job-1",
    "heartbeat_interval": 5,
}


class TestSiteStepScript:
    def _site(self, **overrides):
        kwargs = {
            **SITE_KWARGS,
            "site_tier": "/tier",
            "store_host": "h:1",
            "site_store": SiteStore(
                project_id="proj", exclude=["tmp/*"], lazy=["big/*", "raw/*"]
            ),
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def test_without_a_site_store_the_script_is_unchanged(self):
        with_tier = build_wrapper_script(
            **SITE_KWARGS, site_tier="/tier", store_host="h:1"
        )
        bare = build_wrapper_script(**SITE_KWARGS)
        assert with_tier == (GOLDEN / "wrapper_no_site_store.sh").read_text()
        assert bare == (GOLDEN / "wrapper_no_site_store_no_tier.sh").read_text()

    def test_materialises_between_the_probe_and_snakemake(self):
        script = self._site()
        probe = script.index(f"import {PLUGIN_MODULE}")
        materialise = script.index("pypsa_app_snapshot materialise")
        snakemake = script.index("snakemake --unlock")
        assert probe < materialise < snakemake
        line = script.splitlines()[
            next(
                i
                for i, ln in enumerate(script.splitlines())
                if "pypsa_app_snapshot materialise" in ln
            )
        ]
        assert 'PYTHONPATH="$CTL/snapshot"' in line
        assert "--workdir /work/p" in line
        assert "--tier /tier" in line
        assert "--host h:1" in line
        assert '--token-file "$CTL/store-token"' in line
        assert "--project proj" in line
        assert "--lazy 'big/*' --lazy 'raw/*'" in line

    def test_a_failed_materialise_writes_its_reason_and_exits(self):
        script = self._site()
        assert shlex.quote(REASON_MATERIALISE_FAILED) in script
        block = script[script.index("pypsa_app_snapshot materialise") :]
        block = block[: block.index("fi\n")]
        assert '> "$CTL/reason"' in block
        assert 'echo 1 > "$CTL/exitcode"' in block
        assert "exit 1" in block

    def test_proposal_runs_after_snakemake_and_exitcode_stays_last(self):
        script = self._site()
        snakemake = script.index("--rerun-incomplete")
        proposal = script.index('bash "$CTL/proposal.sh" || true')
        heartbeat_kill = script.rindex('kill "$HEARTBEAT_PID"')
        exitcode = script.rindex('echo "$SNAKEMAKE_EXIT" > "$CTL/exitcode"')
        assert snakemake < proposal < heartbeat_kill < exitcode
        assert script.rstrip().endswith('> "$CTL/exitcode"')

    def test_the_proposal_script_holds_the_resolved_interpreter_and_the_arguments(self):
        script = self._site()
        assert "sys.executable" in script
        assert "$CTL/proposal.sh" in script
        assert "propose" in script
        assert "deliver" in script
        assert "timeout 900" in script
        assert "--exclude 'tmp/*'" in script
        assert "--run-id job-1" in script
        assert "delivered.json" in script
        assert "proposal.json" in script
