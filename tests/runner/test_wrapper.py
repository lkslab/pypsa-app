from __future__ import annotations

import os
import re
import subprocess
import time
from typing import TYPE_CHECKING

import pytest

from runner.wrapper import (
    PLUGIN_MODULE,
    PLUGIN_NAME,
    REASON_LOGGER_UNAVAILABLE,
    REASON_PIXI_INSTALL_FAILED,
    build_wrapper_script,
)
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from pathlib import Path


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
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def test_captures_pid(self):
        script = self._build()
        assert 'echo $$ > "$CTL/pid"' in script

    def test_captures_exit_code(self):
        script = self._build()
        assert 'echo $? > "$CTL/exitcode"' in script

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

    def test_output_identical_to_the_pre_cache_script_when_cache_dir_unset(self):
        script = self._build()
        assert script == (
            "#!/bin/bash\n"
            "CTL=/work/project/.pypsa-app/runs/job-1\n"
            'echo $$ > "$CTL/pid"\n'
            'export PYTHONPATH="$CTL/plugin${PYTHONPATH:+:$PYTHONPATH}"\n'
            "if ! /opt/pixi install "
            '>> "$CTL/stdout.log" 2>&1; then\n'
            f"    printf '%s\\n' '{REASON_PIXI_INSTALL_FAILED}' > \"$CTL/reason\"\n"
            '    echo 1 > "$CTL/exitcode"\n'
            "    exit 1\n"
            "fi\n"
            "if ! /opt/pixi run --no-install python -c "
            '"import snakemake_logger_plugin_pypsa_app" '
            '>> "$CTL/stdout.log" 2>&1; then\n'
            f"    printf '%s\\n' '{REASON_LOGGER_UNAVAILABLE}' > \"$CTL/reason\"\n"
            '    echo 1 > "$CTL/exitcode"\n'
            "    exit 1\n"
            "fi\n"
            "LOGGER_ARGS=(\n"
            '    --logger pypsa-app --logger-pypsa-app-events "$CTL/events.jsonl"\n'
            ")\n"
            "/opt/pixi run --no-install snakemake --unlock "
            '>> "$CTL/stdout.log" 2>&1 || true\n'
            '/opt/pixi run --no-install snakemake "${LOGGER_ARGS[@]}" '
            "--rerun-incomplete \\\n"
            '    >> "$CTL/stdout.log" 2>&1\n'
            'echo $? > "$CTL/exitcode"\n'
        )

    def test_probe_is_no_install_and_appends_to_the_console_log(self):
        script = self._build()
        probe = next(line for line in script.splitlines() if "import " in line)
        assert "run --no-install python -c" in probe
        assert '>> "$CTL/stdout.log" 2>&1' in probe
        assert "/dev/null" not in script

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
        script = self._build(cache_dir="/data/cache")
        gate = script.index("import snakemake_logger_plugin_pypsa_app")
        assert gate < script.index("mkdir -p")
        assert gate < script.index("--unlock")
        assert gate < script.index('"${LOGGER_ARGS[@]}"')

    def test_probe_failure_kills_the_heartbeat_only_when_one_runs(self):
        with_hb = self._build(heartbeat_interval=5)
        block = with_hb[
            with_hb.rindex("if ! ", 0, with_hb.index("import ")) : with_hb.index(
                "LOGGER_ARGS=("
            )
        ]
        assert 'kill "$HEARTBEAT_PID" 2>/dev/null || true' in block
        assert "kill" not in self._build()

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

    def test_no_default_install_step_with_a_setup_script(self):
        script = self._build(setup_script="true")
        assert "/opt/pixi install" not in script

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
            cache_dir=str(tmp_path / "cache"),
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
            tmp_path / "cache" / "output-cache"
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

    def test_no_cache_flags_or_env_when_cache_dir_unset(self):
        script = self._build()
        assert "--cache" not in script
        assert "SNAKEMAKE_OUTPUT_CACHE" not in script

    def test_no_rm_rf_when_cache_dir_unset(self):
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
            "cache_dir": "/data/cache",
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def test_mkdir_creates_the_shared_output_cache_and_the_per_job_storage_dir(self):
        script = self._build()
        assert "mkdir -p /data/cache/output-cache /data/cache/storage/job-1" in script

    def test_exports_the_output_cache_env_var(self):
        script = self._build()
        assert "export SNAKEMAKE_OUTPUT_CACHE=/data/cache/output-cache" in script

    def test_storage_prefix_is_scoped_to_the_job_id(self):
        script = self._build(job_id="job-2")
        assert "/data/cache/storage/job-2" in script
        assert "/data/cache/storage/job-1" not in script

    def test_cache_flags_sit_directly_after_logger_args_and_before_configfile(self):
        script = self._build(configfile="config/test/config.yaml")
        assert (
            '"${LOGGER_ARGS[@]}" --cache --local-storage-prefix '
            "/data/cache/storage/job-1 --configfile config/test/config.yaml" in script
        )

    def test_rerun_incomplete_precedes_the_caller_args_with_cache(self):
        script = self._build(snakemake_args=["--cores", "4"])
        assert "--rerun-incomplete --cores 4" in script
        assert script.count("--rerun-incomplete") == 1

    def test_cache_dir_with_a_space_is_quoted_everywhere_it_appears(self):
        script = self._build(cache_dir="/data/with space/cache")
        assert (
            "mkdir -p '/data/with space/cache/output-cache' "
            "'/data/with space/cache/storage/job-1'" in script
        )
        assert (
            "export SNAKEMAKE_OUTPUT_CACHE="
            "'/data/with space/cache/output-cache'" in script
        )
        assert "--local-storage-prefix '/data/with space/cache/storage/job-1'" in script

    def test_cache_root_flag_carries_the_quoted_output_cache_path(self):
        script = self._build(cache_dir="/data/with space/cache")
        logger_args = script[script.index("LOGGER_ARGS=(") : script.index(")\n")]
        assert (
            "    --logger-pypsa-app-cache-root '/data/with space/cache/output-cache'\n"
            in logger_args
        )

    def test_removes_the_storage_prefix_after_snakemake_exits(self):
        script = self._build()
        assert "rm -rf /data/cache/storage/job-1" in script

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

    def test_no_heartbeat_loop_when_interval_unset(self):
        script = self._build(heartbeat_interval=None)
        assert "heartbeat" not in script
        assert "HEARTBEAT_PID" not in script

    def test_default_output_byte_identical_to_the_heartbeat_free_script(self):
        script = self._build(heartbeat_interval=None)
        assert script == (
            "#!/bin/bash\n"
            "CTL=/work/project/.pypsa-app/runs/job-1\n"
            'echo $$ > "$CTL/pid"\n'
            'export PYTHONPATH="$CTL/plugin${PYTHONPATH:+:$PYTHONPATH}"\n'
            "if ! /opt/pixi install "
            '>> "$CTL/stdout.log" 2>&1; then\n'
            f"    printf '%s\\n' '{REASON_PIXI_INSTALL_FAILED}' > \"$CTL/reason\"\n"
            '    echo 1 > "$CTL/exitcode"\n'
            "    exit 1\n"
            "fi\n"
            "if ! /opt/pixi run --no-install python -c "
            '"import snakemake_logger_plugin_pypsa_app" '
            '>> "$CTL/stdout.log" 2>&1; then\n'
            f"    printf '%s\\n' '{REASON_LOGGER_UNAVAILABLE}' > \"$CTL/reason\"\n"
            '    echo 1 > "$CTL/exitcode"\n'
            "    exit 1\n"
            "fi\n"
            "LOGGER_ARGS=(\n"
            '    --logger pypsa-app --logger-pypsa-app-events "$CTL/events.jsonl"\n'
            ")\n"
            "/opt/pixi run --no-install snakemake --unlock "
            '>> "$CTL/stdout.log" 2>&1 || true\n'
            '/opt/pixi run --no-install snakemake "${LOGGER_ARGS[@]}" '
            "--rerun-incomplete \\\n"
            '    >> "$CTL/stdout.log" 2>&1\n'
            'echo $? > "$CTL/exitcode"\n'
        )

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
            "sleep 5; done ) &\nHEARTBEAT_PID=$!\n" in script
        )

    def test_touch_loop_starts_right_after_the_pid_line(self):
        script = self._build()
        lines = script.splitlines()
        pid_index = lines.index('echo $$ > "$CTL/pid"')
        assert lines[pid_index + 1] == (
            '( while kill -0 "$$" 2>/dev/null; do touch "$CTL/heartbeat"; '
            "sleep 5; done ) &"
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
        script = self._build(cache_dir="/data/cache")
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
            deadline = time.time() + 5
            while not pid_path.exists() and time.time() < deadline:
                time.sleep(0.05)
            assert pid_path.exists(), "pid file never appeared"
            pid = int(pid_path.read_text().strip())
            pgid = os.getpgid(pid)

            heartbeat_path = control_dir / "heartbeat"
            deadline = time.time() + 5
            while not heartbeat_path.exists() and time.time() < deadline:
                time.sleep(0.05)
            assert heartbeat_path.exists(), "heartbeat file never appeared"
            first_mtime = heartbeat_path.stat().st_mtime_ns

            second_mtime = first_mtime
            deadline = time.time() + 5
            while second_mtime == first_mtime and time.time() < deadline:
                time.sleep(0.1)
                second_mtime = heartbeat_path.stat().st_mtime_ns
            assert second_mtime > first_mtime, "heartbeat mtime never advanced"

            proc.wait(timeout=10)
            assert (control_dir / "exitcode").read_text().strip() == "0"

            # The heartbeat subshell is killed right before the exit-code
            # file is written, so no *new* touch happens once the script has
            # exited (the exact instant its last `sleep` child, orphaned by
            # the kill, itself exits is not guaranteed, only bounded by
            # `heartbeat_interval`).
            mtime_at_exit = heartbeat_path.stat().st_mtime_ns
            time.sleep(2)
            assert heartbeat_path.stat().st_mtime_ns == mtime_at_exit

            # The heartbeat subshell shares the wrapper's process group and
            # is killed right before the exit-code file is written, so the
            # group should end up with no live process at all, within a
            # bound of one heartbeat interval.
            deadline = time.time() + 5
            group_empty = False
            while time.time() < deadline:
                try:
                    os.killpg(pgid, 0)
                except ProcessLookupError:
                    group_empty = True
                    break
                time.sleep(0.1)
            assert group_empty, "a heartbeat process outlived the script"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


class TestSetupScript:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
            "job_id": "job-1",
        }
        kwargs.update(overrides)
        return build_wrapper_script(**kwargs)

    def _run(self, tmp_path: Path, setup_script: str, **overrides):
        control_dir = tmp_path / "ctl"
        control_dir.mkdir()
        pixi_home = tmp_path / "pixi_home"
        pixi_home.mkdir()
        pixi = write_fake_pixi(pixi_home, argv_log=tmp_path / "argv.log")
        script = build_wrapper_script(
            pixi_path=str(pixi),
            control_dir=str(control_dir),
            configfile=None,
            snakemake_args=[],
            job_id="job-1",
            setup_script=setup_script,
            **overrides,
        )
        script_path = control_dir / "run.sh"
        script_path.write_text(script)
        script_path.chmod(0o755)
        subprocess.run([str(script_path)], cwd=tmp_path, check=False, timeout=30)
        return control_dir

    def test_none_leaves_the_script_unchanged(self):
        assert self._build(setup_script=None) == self._build()
        assert "pypsa_app_setup" not in self._build()

    def test_block_sits_after_pythonpath_and_before_the_first_pixi(self):
        script = self._build(setup_script="echo hi")
        assert (
            script.index("export PYTHONPATH")
            < script.index("pypsa_app_setup() {")
            < script.index("/opt/pixi")
        )
        assert "pypsa_app_setup() {\n    echo hi\n}\n" in script

    def test_failure_block_kills_the_heartbeat_only_when_one_runs(self):
        assert 'kill "$HEARTBEAT_PID"' in self._build(
            setup_script="return 1", heartbeat_interval=5
        )
        assert "kill" not in self._build(setup_script="return 1")

    def test_success_lands_in_the_console_log_and_snakemake_runs(
        self, tmp_path: Path
    ) -> None:
        control_dir = self._run(tmp_path, "echo hi; return 0")
        assert "hi" in (control_dir / "stdout.log").read_text()
        assert (tmp_path / "argv.log").exists()
        assert (control_dir / "exitcode").read_text().strip() == "0"

    def test_failure_writes_the_exit_code_and_skips_pixi(self, tmp_path: Path) -> None:
        control_dir = self._run(
            tmp_path,
            'echo "$HEARTBEAT_PID" > "$CTL/hb.pid"; '
            'echo boom > "$CTL/reason"; return 7',
            heartbeat_interval=1,
        )
        assert (control_dir / "exitcode").read_text().strip() == "7"
        assert (control_dir / "reason").read_text().strip() == "boom"
        assert (control_dir / "reason").stat().st_mtime_ns <= (
            control_dir / "exitcode"
        ).stat().st_mtime_ns
        # pixi never ran: the fake logs its argv on every call.
        assert not (tmp_path / "argv.log").exists()

        hb_pid = int((control_dir / "hb.pid").read_text())
        deadline = time.time() + 2
        alive = True
        while alive and time.time() < deadline:
            try:
                os.kill(hb_pid, 0)
            except ProcessLookupError:
                alive = False
            else:
                time.sleep(0.05)
        assert not alive, "heartbeat subshell outlived the failed setup"


class TestEnvManifest:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
            "job_id": "job-1",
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

    def test_manifest_with_a_setup_script_is_rejected(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            self._build(env_manifest="/m/pixi.toml", setup_script="true")
