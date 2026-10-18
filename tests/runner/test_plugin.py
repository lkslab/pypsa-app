from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from snakemake_interface_logger_plugins import common
from snakemake_interface_logger_plugins.registry.plugin import Plugin

import runner.caching
from pypsa_app.backend.services.runs import record
from runner.plugin import DEPLOYED_PACKAGE, plugin_files
from runner.plugin import snakemake_logger_plugin_pypsa_app as plugin
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    EVENT_NAMES,
    OUTPUT_CACHE_ENV,
    TAIL_BYTES,
    LogHandler,
    LogHandlerSettings,
)
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    exception_line as plugin_exception_line,
)
from runner.wrapper import PLUGIN_MODULE
from tests.helpers import evidence


@pytest.mark.parametrize(
    "text",
    [
        (
            "Traceback (most recent call last):\n"
            '  File "/x.py", line 1, in f\n'
            "    f()\n"
            "ValueError: bad"
        ),
        (
            'CalledProcessError in file "/w/Snakefile", line 12:\n'
            "Command 'false' returned non-zero exit status 1.\n"
            '  File "/w/Snakefile", line 12, in __rule_solve'
        ),
        'WorkflowError in file "/w/Snakefile", line 3.',
        'RuleException:\n  File "/w/Snakefile", line 12, in __rule_solve',
        (
            "RuleException:\n"
            'CalledProcessError in file "/w/Snakefile", line 12:\n'
            "Command 'false' returned non-zero exit status 1."
        ),
        "Error: bad API call",
        "Error: no such rule.",
        "Cancelling snakemake on user request.",
        "",
    ],
)
def test_exception_line_matches_the_projections_copy(text: str) -> None:
    """The plugin can't import the app, so it duplicates `exception_line`.
    Pin the two copies together on every error shape Snakemake logs."""
    assert plugin_exception_line(text) == record.exception_line(text)


def test_output_cache_env_matches_runner_caching() -> None:
    """The plugin can't import `runner` (see its module docstring), so it
    duplicates `OUTPUT_CACHE_ENV` as a literal instead. Pin the two spellings
    together so a rename on one side fails here instead of silently
    classifying every job as `null` in KVM/integration runs only.
    """
    assert OUTPUT_CACHE_ENV == runner.caching.OUTPUT_CACHE_ENV


def _record(event: str | None, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="snakemake",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg=extra.pop("msg", ""),
        args=(),
        exc_info=None,
    )
    if event is not None:
        record.event = event  # type: ignore[attr-defined]
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def _handler(path) -> LogHandler:
    settings = LogHandlerSettings(events=str(path))
    return LogHandler(common_settings=object(), settings=settings)  # type: ignore[arg-type]


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


class TestLogHandlerSettings:
    def test_has_exactly_one_required_field(self):
        fields = dataclasses.fields(LogHandlerSettings)
        required = [f.name for f in fields if f.metadata.get("required")]
        assert [f.name for f in fields] == ["events"]
        assert required == ["events"]


class TestPluginRegistration:
    def test_cli_prefix_matches_the_wrapper_flags(self):
        name = PLUGIN_MODULE.removeprefix(common.logger_plugin_module_prefix).replace(
            "_", "-"
        )
        plugin = Plugin(
            _name=name,
            log_handler=LogHandler,
            _logger_settings_cls=LogHandlerSettings,
        )
        assert plugin.cli_prefix == "logger-pypsa-app"

    def test_deployed_shape_registers_and_builds_cli_args(self, tmp_path: Path) -> None:
        """`PluginRegistryBase.collect_plugins` walks `pkgutil.iter_modules()`
        and skips anything where `not moduleinfo.ispkg`, so a flat
        `<module>.py` on `sys.path` is silently never registered — only the
        package shape `ShellBackend.create` deploys (`plugin_files`)
        is discovered. Runs in a subprocess of this interpreter: the
        registry is a process-wide singleton, and a fresh process is cleaner
        than resetting `LoggerPluginRegistry._instance` in-process.

        Also drives `register_cli_args` and parses a real argument through
        it: `dataclass_field_to_argument_args` falls back to `field.type` for
        argparse's `type=` kwarg, and under `from __future__ import
        annotations` that is the *string* `"str | None"`, not a type — a
        plain `ArgumentParser` reproduces the same crash Snakemake's own CLI
        construction hit without needing Snakemake installed.
        """
        for relpath, text in plugin_files().items():
            deployed = tmp_path / relpath
            deployed.parent.mkdir(parents=True, exist_ok=True)
            deployed.write_text(text)

        probe = (
            "import argparse\n"
            "import snakemake_interface_logger_plugins.registry as r\n"
            "reg = r.LoggerPluginRegistry()\n"
            "print(reg.get_registered_plugins())\n"
            "parser = argparse.ArgumentParser()\n"
            "reg.register_cli_args(parser)\n"
            "ns = parser.parse_args(['--logger-pypsa-app-events', '/tmp/x.jsonl'])\n"
            "print(ns.logger_pypsa_app_events)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        )

        stdout_lines = result.stdout.splitlines()
        assert stdout_lines[0] == "['pypsa-app']"
        assert stdout_lines[1] == "/tmp/x.jsonl"


def test_plugin_files_are_the_package_sources() -> None:
    package = Path(plugin.__file__).parent
    files = plugin_files()
    assert list(files) == [
        f"{DEPLOYED_PACKAGE}/__init__.py",
        f"{DEPLOYED_PACKAGE}/events.py",
    ]
    for relpath, text in files.items():
        assert text == (package / Path(relpath).name).read_text(encoding="utf-8")


class TestEmit:
    def test_workflow_started(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(
            _record(
                "workflow_started",
                snakefile="/wf/Snakefile",
                cwd="/wf",
                cmd="snakemake --cores 4",
                snakemake_version="9.0.0",
            )
        )
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "workflow_started"
        assert line["snakefile"] == "/wf/Snakefile"
        assert line["workdir"] == "/wf"
        assert line["command_line"] == "snakemake --cores 4"
        assert line["snakemake_version"] == "9.0.0"
        assert "ts" in line

    def test_rulegraph(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("rulegraph", rulegraph={"nodes": []}))
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "rulegraph"
        assert line["rulegraph"] == {"nodes": []}

    def test_job_info(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(
            _record(
                "job_info",
                jobid=1,
                rule_name="my_rule",
                wildcards={"sample": "A"},
                resources={"mem_mb": 1000},
                threads=2,
                shellcmd="echo hi",
                input=["a.txt"],
                output=["b.txt"],
                log=["log.txt"],
                benchmark=None,
                reason="Missing output files",
                local=False,
            )
        )
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "job_info"
        assert line["jobid"] == 1
        assert line["rule"] == "my_rule"
        assert line["wildcards"] == {"sample": "A"}
        assert line["resources"] == {"mem_mb": 1000}
        assert line["threads"] == 2
        assert line["shellcmd"] == "echo hi"
        assert line["input"] == ["a.txt"]
        assert line["output"] == ["b.txt"]
        assert line["log"] == ["log.txt"]
        assert line["benchmark"] is None
        assert line["reason"] == "Missing output files"
        assert line["local"] is False

    def test_job_started(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_started", jobs=[1, 2, 3]))
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "job_started"
        assert line["jobs"] == [1, 2, 3]

    def test_job_finished(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_finished", job_id=7))
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "job_finished"
        assert line["jobid"] == 7

    def test_job_error_joins_rule_msg_when_set(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(
            _record(
                "job_error",
                msg="rule failed",
                jobid=3,
                rule_name="my_rule",
                rule_msg="see the log",
                log=["log.txt"],
                shellcmd="false",
                aux={"code": 1},
            )
        )
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "job_error"
        assert line["jobid"] == 3
        assert line["rule"] == "my_rule"
        assert "rule failed" in line["message"]
        assert "see the log" in line["message"]
        assert line["log"] == ["log.txt"]
        assert line["shellcmd"] == "false"
        assert line["aux"] == {"code": 1}

    def test_job_error_without_rule_msg(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_error", msg="rule failed", jobid=3))
        handler.close()
        (line,) = _lines(path)
        assert line["message"] == "rule failed"

    def test_progress(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("progress", done=2, total=10))
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "progress"
        assert line["done"] == 2
        assert line["total"] == 10

    def test_error(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(
            _record(
                "error",
                msg="boom",
                exception="ValueError",
                rule_name="my_rule",
                location="Snakefile:12",
                traceback="Traceback ...",
                file="Snakefile",
                line=12,
            )
        )
        handler.close()
        (line,) = _lines(path)
        assert line["event"] == "error"
        assert line["message"] == "boom"
        assert line["exception"] == "ValueError"
        assert line["rule"] == "my_rule"
        assert line["location"] == "Snakefile:12"
        assert line["traceback"] == "Traceback ..."
        assert line["file"] == "Snakefile"
        assert line["line"] == 12

    def test_error_missing_fields_serialize_as_null(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("error", msg="boom"))
        handler.close()
        (line,) = _lines(path)
        assert line["rule"] is None
        assert line["location"] is None
        assert line["traceback"] is None
        assert line["file"] is None
        assert line["line"] is None

    def test_missing_attribute_serializes_as_null(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_finished"))
        handler.close()
        (line,) = _lines(path)
        assert line["jobid"] is None

    def test_record_without_event_writes_nothing(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record(None))
        handler.close()
        assert path.read_text() == ""

    @pytest.mark.parametrize("event", ["shellcmd", "run_info", "debug_dag"])
    def test_events_outside_the_set_write_nothing(self, tmp_path, event):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record(event))
        handler.close()
        assert path.read_text() == ""

    def test_namedlist_shaped_resources_keep_their_names(self, tmp_path):
        """Snakemake hands `resources` over as a `Namedlist`: a `list` subclass

        that also supports named, dict-like access through `.items()`/`.keys()`
        (unlike `wildcards`, which Snakemake already unwraps to a plain dict
        before logging). The plain-list branch would otherwise flatten it to
        `["/tmp", 1000]` and lose which value is which.
        """

        class FakeNamedlist(list):
            def __init__(self, mapping: dict[str, object]) -> None:
                super().__init__(mapping.values())
                self._mapping = mapping

            def items(self):
                return self._mapping.items()

            def keys(self):
                return self._mapping.keys()

        resources = FakeNamedlist({"tmpdir": "/tmp", "mem_mb": 1000})
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", resources=resources))
        handler.close()
        (line,) = _lines(path)
        assert line["resources"] == {"tmpdir": "/tmp", "mem_mb": 1000}

    def test_non_json_resource_value_is_stringified(self, tmp_path):
        class Weird:
            def __str__(self) -> str:
                return "weird-value"

        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", resources={"custom": Weird()}))
        handler.close()
        (line,) = _lines(path)
        assert line["resources"] == {"custom": "weird-value"}

    def test_flushes_after_each_emit(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("progress", done=1, total=2))
        # Read via a separate handle without closing the writer, proving the
        # write was flushed rather than buffered.
        assert len(_lines(path)) == 1
        handler.emit(_record("progress", done=2, total=2))
        assert len(_lines(path)) == 2
        handler.close()

    def test_creates_parent_directories(self, tmp_path):
        path = tmp_path / "nested" / "dir" / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("progress", done=1, total=1))
        handler.close()
        assert path.exists()


class TestBenchmark:
    def _write_benchmark_tsv(
        self, tmp_path, rows="s\tmax_rss\tcpu_time\tio_in\tio_out\n"
    ) -> str:
        bench_path = tmp_path / "bench.tsv"
        bench_path.write_text(rows)
        return str(bench_path)

    def test_job_finished_emits_benchmark_after_job_info_with_path(self, tmp_path):
        path = tmp_path / "events.jsonl"
        bench_path = tmp_path / "bench.tsv"
        bench_path.write_text(
            "s\th:m:s\tmax_rss\tmax_vms\tmax_uss\tmax_pss\tio_in\tio_out\t"
            "mean_load\tcpu_time\n"
            "12.5\t0:00:12\t100.0\t120.0\t90.0\t95.0\t1.5\t-\t50.0\t10.0\n"
        )
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, benchmark=str(bench_path)))
        handler.emit(_record("job_finished", job_id=1))
        handler.close()
        lines = _lines(path)
        assert [line["event"] for line in lines] == [
            "job_info",
            "job_finished",
            "benchmark",
        ]
        benchmark = lines[2]
        assert benchmark["jobid"] == 1
        assert benchmark["s"] == 12.5
        assert benchmark["max_rss"] == 100.0
        assert benchmark["cpu_time"] == 10.0
        assert benchmark["io_in"] == 1.5
        assert benchmark["io_out"] is None

    def test_job_finished_with_no_benchmark_path_emits_no_benchmark_event(
        self, tmp_path
    ):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, benchmark=None))
        handler.emit(_record("job_finished", job_id=1))
        handler.close()
        lines = _lines(path)
        assert [line["event"] for line in lines] == ["job_info", "job_finished"]

    def test_job_finished_with_missing_benchmark_file_emits_nothing_and_does_not_raise(
        self, tmp_path
    ):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(
            _record("job_info", jobid=1, benchmark=str(tmp_path / "does-not-exist.tsv"))
        )
        handler.emit(_record("job_finished", job_id=1))
        handler.close()
        lines = _lines(path)
        assert [line["event"] for line in lines] == ["job_info", "job_finished"]

    def test_job_finished_with_no_prior_job_info_emits_no_benchmark_event(
        self, tmp_path
    ):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_finished", job_id=42))
        handler.close()
        lines = _lines(path)
        assert [line["event"] for line in lines] == ["job_finished"]


class TestHandlerContract:
    def test_flags(self, tmp_path):
        handler = _handler(tmp_path / "events.jsonl")
        assert handler.writes_to_stream is False
        assert handler.writes_to_file is False
        assert handler.has_filter is True
        assert handler.has_formatter is True
        assert handler.needs_rulegraph is True
        handler.close()

    def test_event_names_has_nine_entries(self):
        assert len(EVENT_NAMES) == 9


class TestCacheOutcome:
    """`job_finished` gains a `cache` field classifying a job's cache outcome.

    A hit's cache file predates the job's `job_started` reference (fetched by
    symlink, never touched). A store's postdates it (moved into the cache and
    chmod'd during the job). A 10ms sleep separates the two timestamps
    wherever their order matters, since both come from the same filesystem.
    """

    def _store(self, cache_file: Path) -> None:
        """Simulate Snakemake's cache store, writing the file then chmodding it.

        The chmod is what bumps ctime in the real cache. Writing alone would
        already set it, so the fixture chmods explicitly to match the
        behavior `_classify` relies on.
        """
        cache_file.write_text("cached")
        cache_file.chmod(0o444)

    def test_hit_when_cache_file_predates_job_started(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        cache_file = cache_root / "abc123"
        self._store(cache_file)
        time.sleep(0.01)

        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["out.txt"]))
        handler.emit(_record("job_started", jobs=[1]))
        (tmp_path / "out.txt").symlink_to(cache_file)
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        lines = _lines(path)
        finished = next(line for line in lines if line["event"] == "job_finished")
        assert finished["cache"] == "hit"

    def test_stored_when_cache_file_postdates_job_started(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        cache_file = cache_root / "abc123"

        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["out.txt"]))
        handler.emit(_record("job_started", jobs=[1]))
        time.sleep(0.01)
        self._store(cache_file)
        (tmp_path / "out.txt").symlink_to(cache_file)
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        (finished,) = [line for line in _lines(path) if line["event"] == "job_finished"]
        assert finished["cache"] == "stored"

    def test_regular_file_output_is_null(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))
        (tmp_path / "out.txt").write_text("copied, not linked")

        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["out.txt"]))
        handler.emit(_record("job_started", jobs=[1]))
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        (finished,) = [line for line in _lines(path) if line["event"] == "job_finished"]
        assert finished["cache"] is None

    def test_symlink_outside_cache_root_is_null(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        elsewhere = tmp_path / "elsewhere.txt"
        elsewhere.write_text("not the cache")
        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))

        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["out.txt"]))
        handler.emit(_record("job_started", jobs=[1]))
        (tmp_path / "out.txt").symlink_to(elsewhere)
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        (finished,) = [line for line in _lines(path) if line["event"] == "job_finished"]
        assert finished["cache"] is None

    def test_env_var_unset_is_null_even_with_a_valid_cache_symlink(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        cache_file = cache_root / "abc123"
        self._store(cache_file)
        monkeypatch.delenv(OUTPUT_CACHE_ENV, raising=False)

        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["out.txt"]))
        handler.emit(_record("job_started", jobs=[1]))
        (tmp_path / "out.txt").symlink_to(cache_file)
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        (finished,) = [line for line in _lines(path) if line["event"] == "job_finished"]
        assert finished["cache"] is None

    def test_directory_output_classified_by_its_first_entry(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        cache_file = cache_root / "abc123"
        self._store(cache_file)
        time.sleep(0.01)

        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["outdir"]))
        handler.emit(_record("job_started", jobs=[1]))
        outdir = tmp_path / "outdir"
        outdir.mkdir()
        # `.` sorts before every real entry, so a hit's `.snakemake_timestamp`
        # marker (written by Snakemake's postprocess touch, after the fetch)
        # must not be mistaken for the cached entry itself.
        (outdir / ".snakemake_timestamp").write_text("")
        (outdir / "a_entry").symlink_to(cache_file)
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        (finished,) = [line for line in _lines(path) if line["event"] == "job_finished"]
        assert finished["cache"] == "hit"

    def test_reference_is_events_file_mtime_not_the_plugin_clock(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        cache_file = cache_root / "abc123"

        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_info", jobid=1, output=["out.txt"]))
        # Patched to a value no real ctime can exceed before job_started. A
        # mtime-based reference stays untouched and still yields `"stored"`,
        # while one that read `time.time()` at job_started would record
        # infinity and wrongly yield `"hit"`.
        monkeypatch.setattr(time, "time", lambda: float("inf"))
        handler.emit(_record("job_started", jobs=[1]))
        time.sleep(0.01)
        self._store(cache_file)
        (tmp_path / "out.txt").symlink_to(cache_file)
        handler.emit(_record("job_finished", job_id=1))
        handler.close()

        (finished,) = [line for line in _lines(path) if line["event"] == "job_finished"]
        assert finished["cache"] == "stored"

    def test_job_finished_without_prior_job_info_is_null_and_does_not_raise(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        cache_root = tmp_path / "cache"
        cache_root.mkdir()
        monkeypatch.setenv(OUTPUT_CACHE_ENV, str(cache_root))

        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_record("job_finished", job_id=42))
        handler.close()

        (finished,) = _lines(path)
        assert finished["cache"] is None


# Snakemake 9.27's `print_exception` shape: the ERROR record carries only the
# class name in `exception` and the formatted traceback as its message, with
# no jobid, rule or `traceback` attribute. It precedes the job's JOB_ERROR,
# which carries no exception text of its own.
_CACHE_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "    os.symlink(cachefile, outputfile)\n"
    "FileExistsError: [Errno 17] File exists: 'resources/networks/base.nc'"
)


def _snakemake_error(thread: int = 1, msg: str = _CACHE_TRACEBACK) -> logging.LogRecord:
    record = _record("error", msg=msg, exception="FileExistsError")
    record.levelno = logging.ERROR
    record.thread = thread
    return record


def _snakemake_job_error(
    jobid: int, rule: str = "base_network", thread: int = 1
) -> logging.LogRecord:
    record = _record(
        "job_error",
        msg=f"Error in rule {rule}:",
        jobid=jobid,
        rule_name=rule,
        log=[],
    )
    record.levelno = logging.ERROR
    record.thread = thread
    return record


class TestErrorPairing:
    def test_job_error_carries_the_preceding_error_of_its_thread(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error())
        handler.emit(_snakemake_job_error(4))
        handler.close()
        error, job_error = _lines(path)
        assert error["event"] == "error"
        assert error["exception"] == "FileExistsError"
        assert error["message"] == _CACHE_TRACEBACK
        assert job_error["event"] == "job_error"
        assert job_error["exception"] == (
            "FileExistsError: [Errno 17] File exists: 'resources/networks/base.nc'"
        )
        assert job_error["traceback"] == _CACHE_TRACEBACK

    def test_error_event_keeps_its_fields(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error())
        handler.emit(_snakemake_job_error(4))
        handler.close()
        error, _ = _lines(path)
        assert set(error) - {"ts", "event"} == {
            "exception",
            "message",
            "rule",
            "location",
            "traceback",
            "file",
            "line",
        }

    def test_interleaved_threads_keep_their_own_exception(self, tmp_path):
        other = "Traceback (most recent call last):\nValueError: bad input"
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error(thread=1))
        handler.emit(_snakemake_error(thread=2, msg=other))
        handler.emit(_snakemake_job_error(7, rule="solve", thread=2))
        handler.emit(_snakemake_job_error(4, thread=1))
        handler.close()
        by_job = {
            line["jobid"]: line for line in _lines(path) if line["event"] == "job_error"
        }
        assert by_job[7]["exception"] == "ValueError: bad input"
        assert by_job[7]["traceback"] == other
        assert by_job[4]["traceback"] == _CACHE_TRACEBACK

    def test_unrelated_record_clears_the_buffer(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error())
        progress = _record("progress", done=1, total=3)
        progress.thread = 1
        handler.emit(progress)
        handler.emit(_snakemake_job_error(4))
        handler.close()
        job_error = _lines(path)[-1]
        assert "exception" not in job_error
        assert "traceback" not in job_error

    def test_job_error_without_a_preceding_error_carries_no_exception(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_job_error(4))
        handler.close()
        (job_error,) = _lines(path)
        assert "exception" not in job_error
        assert "traceback" not in job_error

    def test_error_without_a_following_job_error_writes_only_itself(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error())
        handler.close()
        (error,) = _lines(path)
        assert error["event"] == "error"

    def test_buffer_is_consumed_by_the_first_job_error(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error())
        handler.emit(_snakemake_job_error(4))
        handler.emit(_snakemake_job_error(5))
        handler.close()
        _, first, second = _lines(path)
        assert first["traceback"] == _CACHE_TRACEBACK
        assert "traceback" not in second

    def test_frameless_shell_exit_pairs_no_traceback(self, tmp_path):
        shell_exit = (
            "RuleException:\n"
            'CalledProcessError in file "/w/Snakefile", line 31:\n'
            "Command 'exit 1' returned non-zero exit status 1."
        )
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error(msg=shell_exit))
        handler.emit(_snakemake_job_error(4))
        handler.close()
        job_error = _lines(path)[-1]
        assert job_error["exception"] == (
            "CalledProcessError: Command 'exit 1' returned non-zero exit status 1."
        )
        assert "traceback" not in job_error

    def test_blank_error_message_falls_back_to_the_class_name(self, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error(msg=""))
        handler.emit(_snakemake_job_error(4))
        handler.close()
        job_error = _lines(path)[-1]
        assert job_error["exception"] == "FileExistsError"


def _job_error_with(
    log: list[str] | None = None, aux: dict | None = None, thread: int = 1
) -> logging.LogRecord:
    record = _record(
        "job_error",
        msg="Error in rule solve:",
        jobid=3,
        rule_name="solve",
        log=log if log is not None else [],
        aux=aux,
    )
    record.levelno = logging.ERROR
    record.thread = thread
    return record


def _emit_job_error(tmp_path: Path, record: logging.LogRecord) -> dict:
    path = tmp_path / "events.jsonl"
    handler = _handler(path)
    handler.emit(record)
    handler.close()
    (line,) = _lines(path)
    return line


@pytest.fixture
def workdir(tmp_path, monkeypatch) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class TestEvidence:
    def test_rule_logs_precede_scheduler_logs(self, workdir, tmp_path):
        _write(workdir / "logs/solve.log", evidence.RULE_LOG_NOISE)
        _write(
            workdir / "logs/slurm/smk-gas-5346061.out",
            evidence.SCHEDULER_LOG_ZENODO_504,
        )
        line = _emit_job_error(
            tmp_path,
            _job_error_with(["logs/solve.log"], {"external_jobid": 5346061}),
        )
        assert line["external_jobid"] == "5346061"
        sections = line["evidence"]["sections"]
        assert [(s["kind"], s["path"], s["tail"]) for s in sections] == [
            ("rule-log", "logs/solve.log", evidence.RULE_LOG_NOISE),
            (
                "scheduler-log",
                "logs/slurm/smk-gas-5346061.out",
                evidence.SCHEDULER_LOG_ZENODO_504,
            ),
        ]

    def test_tail_is_capped_and_size_is_full(self, workdir, tmp_path):
        _write(workdir / "big.log", "a" * 6144 + "b" * 4096)
        line = _emit_job_error(tmp_path, _job_error_with(["big.log"]))
        (section,) = line["evidence"]["sections"]
        assert section["size"] == 10240
        assert section["tail"] == "b" * 4096
        assert len(section["tail"].encode()) == TAIL_BYTES

    def test_five_rule_logs_and_two_scheduler_logs_cap_at_four(self, workdir, tmp_path):
        logs = []
        for index in range(5):
            _write(workdir / f"r{index}.log", f"rule {index}")
            logs.append(f"r{index}.log")
        _write(workdir / "logs/slurm/a-5346061.out", "one")
        _write(workdir / "logs/slurm/b-5346061.out", "two")
        line = _emit_job_error(
            tmp_path, _job_error_with(logs, {"external_jobid": 5346061})
        )
        kinds = [s["kind"] for s in line["evidence"]["sections"]]
        assert kinds == ["rule-log"] * 3 + ["scheduler-log"]
        assert line["evidence"]["sections"][3]["path"] == "logs/slurm/a-5346061.out"

    def test_scheduler_log_name_matches_the_id_as_a_whole_number(
        self, workdir, tmp_path
    ):
        _write(workdir / "logs/slurm/smk-gas-5346061.out", "hit")
        _write(workdir / "logs/slurm/smk-gas-15346061.out", "miss")
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": 5346061})
        )
        assert [s["path"] for s in line["evidence"]["sections"]] == [
            "logs/slurm/smk-gas-5346061.out"
        ]

    def test_snakemake_slurm_logs_are_searched_recursively(self, workdir, tmp_path):
        rel = ".snakemake/slurm_logs/solve/wc/5346061.log"
        _write(workdir / rel, "found")
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": 5346061})
        )
        (section,) = line["evidence"]["sections"]
        assert section["path"] == rel
        assert section["kind"] == "scheduler-log"

    def test_scheduler_log_already_listed_is_not_repeated(self, workdir, tmp_path):
        _write(workdir / "logs/slurm/x-5346061.out", "same")
        line = _emit_job_error(
            tmp_path,
            _job_error_with(["logs/slurm/x-5346061.out"], {"external_jobid": 5346061}),
        )
        (section,) = line["evidence"]["sections"]
        assert section["kind"] == "rule-log"

    def test_sacct_fills_the_signal(self, workdir, tmp_path, monkeypatch):
        bin_dir = tmp_path / "bin"
        evidence.write_sacct_stub(bin_dir, "OUT_OF_MEMORY|0:125|None")
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": 5346061})
        )
        assert line["evidence"]["signals"] == {
            "sacct": {
                "state": evidence.SACCT_OOM[0],
                "exit_code": evidence.SACCT_OOM[1],
                "reason": evidence.SACCT_OOM[2],
            }
        }

    def test_slow_sacct_yields_no_signal(self, workdir, tmp_path, monkeypatch):
        bin_dir = tmp_path / "bin"
        evidence.write_sacct_stub(bin_dir, "OUT_OF_MEMORY|0:125|None", sleep=7)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setattr(plugin, "SACCT_TIMEOUT_SECONDS", 0.5)
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": 5346061})
        )
        assert line["evidence"]["signals"] == {}

    def test_no_sacct_on_path_yields_no_signal(self, workdir, tmp_path, monkeypatch):
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": 5346061})
        )
        assert line["evidence"]["signals"] == {}

    def test_missing_log_yields_no_section_and_the_event_is_written(
        self, workdir, tmp_path
    ):
        line = _emit_job_error(tmp_path, _job_error_with(["logs/nope.log"]))
        assert line["event"] == "job_error"
        assert line["evidence"] == {"sections": [], "signals": {}}

    def test_empty_rule_log_is_a_section_with_empty_tail(self, workdir, tmp_path):
        _write(workdir / "empty.log", "")
        line = _emit_job_error(tmp_path, _job_error_with(["empty.log"]))
        (section,) = line["evidence"]["sections"]
        assert section["tail"] == ""
        assert section["size"] == 0

    def test_directory_log_path_yields_nothing(self, workdir, tmp_path):
        (workdir / "logdir").mkdir()
        line = _emit_job_error(tmp_path, _job_error_with(["logdir"]))
        assert line["evidence"]["sections"] == []

    def test_absolute_path_inside_cwd_is_stored_relative(self, workdir, tmp_path):
        _write(workdir / "logs/a.log", "inside")
        line = _emit_job_error(tmp_path, _job_error_with([str(workdir / "logs/a.log")]))
        (section,) = line["evidence"]["sections"]
        assert section["path"] == "logs/a.log"

    def test_path_outside_cwd_is_skipped(self, workdir, tmp_path):
        _write(tmp_path / "outside.log", "secret")
        line = _emit_job_error(
            tmp_path,
            _job_error_with([str(tmp_path / "outside.log"), "../outside.log"]),
        )
        assert line["evidence"]["sections"] == []

    def test_local_job_has_no_external_id_and_calls_no_sacct(
        self, workdir, tmp_path, monkeypatch
    ):
        bin_dir = tmp_path / "bin"
        evidence.write_sacct_stub(bin_dir, "X|0:0|None")
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        _write(workdir / "r.log", "rule")
        _write(workdir / "logs/slurm/x-5346061.out", "not searched")
        line = _emit_job_error(tmp_path, _job_error_with(["r.log"]))
        assert line["external_jobid"] is None
        assert [s["kind"] for s in line["evidence"]["sections"]] == ["rule-log"]
        assert line["evidence"]["signals"] == {}

    def test_malformed_id_is_null_and_searches_nothing(
        self, workdir, tmp_path, monkeypatch
    ):
        _write(workdir / "logs/slurm/x-abc.out", "no")
        line = _emit_job_error(tmp_path, _job_error_with([], {"external_jobid": "abc"}))
        assert line["external_jobid"] is None
        assert line["evidence"] == {"sections": [], "signals": {}}

    def test_array_job_id_is_valid(self, workdir, tmp_path):
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": "5346061_3"})
        )
        assert line["external_jobid"] == "5346061_3"

    def test_aux_and_pairing_keys_are_unchanged(self, workdir, tmp_path):
        path = tmp_path / "events.jsonl"
        handler = _handler(path)
        handler.emit(_snakemake_error())
        handler.emit(_job_error_with([], {"external_jobid": 5346061}))
        handler.close()
        job_error = _lines(path)[-1]
        assert job_error["aux"] == {"external_jobid": 5346061}
        assert job_error["traceback"] == _CACHE_TRACEBACK
        assert job_error["exception"].startswith("FileExistsError")

    def test_unparseable_sacct_output_still_writes_the_event(
        self, workdir, tmp_path, monkeypatch
    ):
        bin_dir = tmp_path / "bin"
        evidence.write_sacct_stub(bin_dir, "garbage")
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        _write(workdir / "x.log", "rule")
        line = _emit_job_error(
            tmp_path, _job_error_with(["x.log"], {"external_jobid": 5346061})
        )
        assert line["event"] == "job_error"
        assert [s["path"] for s in line["evidence"]["sections"]] == ["x.log"]
        assert line["evidence"]["signals"] == {}

    def test_failing_directory_scan_keeps_rule_logs_and_sacct(
        self, workdir, tmp_path, monkeypatch
    ):
        bin_dir = tmp_path / "bin"
        evidence.write_sacct_stub(bin_dir, "OUT_OF_MEMORY|0:125|None")
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        _write(workdir / "x.log", "rule")
        _write(workdir / "logs/slurm/a-5346061.out", "sched")

        def boom(*_args, **_kwargs):
            raise OSError

        monkeypatch.setattr(os, "walk", boom)
        line = _emit_job_error(
            tmp_path, _job_error_with(["x.log"], {"external_jobid": 5346061})
        )
        assert [s["path"] for s in line["evidence"]["sections"]] == ["x.log"]
        assert line["evidence"]["signals"]["sacct"]["state"] == "OUT_OF_MEMORY"

    def test_hung_gathering_does_not_stall_emit(self, workdir, tmp_path, monkeypatch):
        bin_dir = tmp_path / "bin"
        evidence.write_sacct_stub(bin_dir, "OUT_OF_MEMORY|0:125|None", sleep=3)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setattr(plugin, "EVIDENCE_TIMEOUT_SECONDS", 0.2)
        started = time.monotonic()
        line = _emit_job_error(
            tmp_path, _job_error_with([], {"external_jobid": 5346061})
        )
        assert time.monotonic() - started < 2
        assert line["evidence"] == {"sections": [], "signals": {}}

    def test_extra_rule_log_does_not_suppress_its_scheduler_log(
        self, workdir, tmp_path
    ):
        logs = [f"r{i}.log" for i in range(3)] + ["logs/slurm/x-5346061.out"]
        for log in logs:
            _write(workdir / log, "t")
        line = _emit_job_error(
            tmp_path, _job_error_with(logs, {"external_jobid": 5346061})
        )
        kinds = [(s["kind"], s["path"]) for s in line["evidence"]["sections"]]
        assert kinds[-1] == ("scheduler-log", "logs/slurm/x-5346061.out")

    def test_absolute_path_through_a_symlinked_cwd_is_stored_relative(
        self, workdir, tmp_path, monkeypatch
    ):
        _write(workdir / "logs/a.log", "inside")
        link = tmp_path / "link"
        link.symlink_to(workdir)
        line = _emit_job_error(tmp_path, _job_error_with([str(link / "logs/a.log")]))
        (section,) = line["evidence"]["sections"]
        assert section["path"] == "logs/a.log"


def test_relative_keeps_the_declared_name_through_a_symlinked_logs_dir(tmp_path):
    real = tmp_path / "work"
    scratch = tmp_path / "scratch"
    real.mkdir()
    scratch.mkdir()
    (scratch / "a.log").write_text("x")
    (real / "logs").symlink_to(scratch)
    cwd = tmp_path / "link"
    cwd.symlink_to(real)

    assert plugin._relative(str(real / "logs/a.log"), cwd) == "logs/a.log"
