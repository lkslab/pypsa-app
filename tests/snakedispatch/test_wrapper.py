from __future__ import annotations

import re

from snakedispatch.wrapper import PLUGIN_MODULE, PLUGIN_NAME, build_wrapper_script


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
        assert "LOGGER_ARGS=()" in script
        assert "LOGGER_ARGS=(" in script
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

    def test_configfile_follows_the_snakemake_args(self):
        """--configfile takes several files, so a target after it would be
        read as a config file; the args go first."""
        script = self._build(
            configfile="config/test/config.yaml", snakemake_args=["results/x.nc"]
        )
        assert "results/x.nc --configfile config/test/config.yaml" in script

    def test_snakemake_args_are_quoted(self):
        script = self._build(snakemake_args=["--cores", "4", "an arg with spaces"])
        assert "--cores 4 'an arg with spaces'" in script

    def test_rerun_incomplete_appended_after_the_caller_args(self):
        script = self._build(snakemake_args=["--cores", "4"])
        assert "--cores 4 --rerun-incomplete" in script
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
        assert script.count('>> "$CTL/stdout.log" 2>&1') == 2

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
            "LOGGER_ARGS=()\n"
            'if /opt/pixi run python -c "import snakemake_logger_plugin_pypsa_app" '
            ">/dev/null 2>&1; then\n"
            "    LOGGER_ARGS=(\n"
            '        --logger pypsa-app --logger-pypsa-app-events "$CTL/events.jsonl"\n'
            "    )\n"
            "fi\n"
            '/opt/pixi run snakemake --unlock >> "$CTL/stdout.log" 2>&1 || true\n'
            '/opt/pixi run snakemake "${LOGGER_ARGS[@]}" --rerun-incomplete \\\n'
            '    >> "$CTL/stdout.log" 2>&1\n'
            'echo $? > "$CTL/exitcode"\n'
        )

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

    def test_rerun_incomplete_appended_after_the_caller_args_with_cache(self):
        script = self._build(snakemake_args=["--cores", "4"])
        assert "--cores 4 --rerun-incomplete" in script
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

    def test_removes_the_storage_prefix_after_snakemake_exits(self):
        script = self._build()
        assert "rm -rf /data/cache/storage/job-1" in script

    def test_storage_prefix_removed_before_the_exit_file_is_written(self):
        script = self._build()
        rm_index = script.index("rm -rf /data/cache/storage/job-1")
        exit_index = script.index('> "$CTL/exitcode"')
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
