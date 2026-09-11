from __future__ import annotations

from snakedispatch.wrapper import PLUGIN_MODULE, PLUGIN_NAME, build_wrapper_script


class TestBuildWrapperScript:
    def _build(self, **overrides):
        kwargs = {
            "pixi_path": "/opt/pixi",
            "control_dir": "/work/project/.pypsa-app/runs/job-1",
            "configfile": None,
            "snakemake_args": [],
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
        assert '> "$CTL/stdout.log" 2>&1' in script

    def test_starts_with_shebang(self):
        script = self._build()
        assert script.startswith("#!/bin/bash\n")
