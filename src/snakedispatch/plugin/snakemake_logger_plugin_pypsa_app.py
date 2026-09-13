"""Standalone Snakemake logger plugin, turns log records into JSONL events.

This module is copied into a run's control directory and imported by
Snakemake itself, running under the workflow's pixi environment rather than
the app's own interpreter, so it must stay importable on Python >= 3.11
(Snakemake 9's floor) with nothing beyond the standard library and
`snakemake_interface_logger_plugins` on the path. Do not import `pypsa_app`,
`snakedispatch` or anything else from this file.

Snakemake derives the plugin name from the module name (the
`snakemake_logger_plugin_` prefix stripped, underscores turned to dashes),
so this file registers as `pypsa-app` and its CLI flags are `--logger
pypsa-app --logger-pypsa-app-events <path>`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from snakemake_interface_logger_plugins.base import LogHandlerBase
from snakemake_interface_logger_plugins.settings import LogHandlerSettingsBase

if TYPE_CHECKING:
    from collections.abc import Callable
    from logging import LogRecord


def _to_jsonsafe(value: object) -> object:
    """Coerce one attribute value into something `json.dumps` can render."""
    if isinstance(value, dict):
        return {str(key): _to_jsonsafe(item) for key, item in value.items()}
    # Snakemake's `resources` (unlike `wildcards`, already unwrapped to a plain
    # dict by the time it reaches this plugin) is handed over as a `Namedlist`,
    # a list subclass that also exposes named access through `.items()`. Check
    # for that dict-like shape before the list branch below, or every name is
    # lost and a resource dict like `{"tmpdir": "/tmp", "mem_mb": 1}` collapses
    # into the plain array `["/tmp", 1]`.
    items = getattr(value, "items", None)
    if callable(items):
        return {str(key): _to_jsonsafe(item) for key, item in items()}
    if isinstance(value, (list, tuple, set)):
        return [_to_jsonsafe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _attr(record: LogRecord, name: str) -> Any:
    return getattr(record, name, None)


def _workflow_started(record: LogRecord) -> dict[str, Any]:
    return {
        "snakefile": _attr(record, "snakefile"),
        "workdir": _attr(record, "cwd"),
        "command_line": _attr(record, "cmd"),
        "snakemake_version": _attr(record, "snakemake_version"),
    }


def _rulegraph(record: LogRecord) -> dict[str, Any]:
    return {"rulegraph": _attr(record, "rulegraph")}


def _job_info(record: LogRecord) -> dict[str, Any]:
    return {
        "jobid": _attr(record, "jobid"),
        "rule": _attr(record, "rule_name"),
        "wildcards": _attr(record, "wildcards"),
        "resources": _attr(record, "resources"),
        "threads": _attr(record, "threads"),
        "shellcmd": _attr(record, "shellcmd"),
        "input": _attr(record, "input"),
        "output": _attr(record, "output"),
        "log": _attr(record, "log"),
        "benchmark": _attr(record, "benchmark"),
        "reason": _attr(record, "reason"),
        "local": _attr(record, "local"),
    }


def _job_started(record: LogRecord) -> dict[str, Any]:
    return {"jobs": _attr(record, "jobs")}


def _job_finished(record: LogRecord) -> dict[str, Any]:
    return {"jobid": _attr(record, "job_id")}


def _job_error(record: LogRecord) -> dict[str, Any]:
    message = record.getMessage()
    rule_msg = _attr(record, "rule_msg")
    if rule_msg:
        message = f"{message} {rule_msg}"
    return {
        "jobid": _attr(record, "jobid"),
        "rule": _attr(record, "rule_name"),
        "message": message,
        "log": _attr(record, "log"),
        "shellcmd": _attr(record, "shellcmd"),
        "aux": _attr(record, "aux"),
    }


def _progress(record: LogRecord) -> dict[str, Any]:
    return {"done": _attr(record, "done"), "total": _attr(record, "total")}


def _error(record: LogRecord) -> dict[str, Any]:
    return {
        "exception": _attr(record, "exception"),
        "message": record.getMessage(),
        "rule": _attr(record, "rule_name"),
        "location": _attr(record, "location"),
        "traceback": _attr(record, "traceback"),
        "file": _attr(record, "file"),
        "line": _attr(record, "line"),
    }


# The five benchmark metrics this plugin extracts from a job's TSV file,
# named after the `benchmark` event's own JSON fields.
_BENCHMARK_FIELDS = ("s", "max_rss", "cpu_time", "io_in", "io_out")


def _parse_benchmark_row(path: Path) -> dict[str, float | None] | None:
    """Parse the first data row of a Snakemake benchmark TSV.

    Returns None when the file is missing, unreadable, or has no data row.
    A `-` or any other non-numeric cell for a tracked column reads as None
    rather than raising.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:  # noqa: PLR2004 header + at least one data row
        return None
    header = lines[0].split("\t")
    values = lines[1].split("\t")
    row = dict(zip(header, values, strict=False))

    def _num(key: str) -> float | None:
        raw = row.get(key)
        if raw is None or raw == "-":
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    return {name: _num(name) for name in _BENCHMARK_FIELDS}


_EVENT_BUILDERS: dict[str, Callable[[LogRecord], dict[str, Any]]] = {
    "workflow_started": _workflow_started,
    "rulegraph": _rulegraph,
    "job_info": _job_info,
    "job_started": _job_started,
    "job_finished": _job_finished,
    "job_error": _job_error,
    "progress": _progress,
    "error": _error,
}

# The nine event names this plugin emits. Eight are derived from the builders
# above so the two lists cannot drift apart; `benchmark` has no builder of its
# own since it is synthesized from a job's benchmark TSV on `job_finished`
# rather than built from a single LogRecord's attributes (see
# `LogHandler._emit_benchmark`). Everything else, a record with no `event`
# attribute, or one of `shellcmd`/`run_info`/`debug_dag`/`resources_info`/
# `group_*`, is dropped.
EVENT_NAMES = frozenset(_EVENT_BUILDERS) | {"benchmark"}


@dataclass
class LogHandlerSettings(LogHandlerSettingsBase):
    """CLI settings for the `pypsa-app` logger plugin, one required path."""

    events: str | None = field(
        default=None,
        metadata={
            "help": "Path to the JSONL file to append run events to.",
            "required": True,
            # `dataclass_field_to_argument_args` falls back to `field.type`
            # for argparse's `type=` kwarg when metadata carries none; under
            # `from __future__ import annotations` that field is the string
            # "str | None", not a type, and argparse's own Optional
            # inference only fires for an actual `Union` object. Spell it
            # out explicitly so argparse gets a callable.
            "type": str,
        },
    )


class LogHandler(LogHandlerBase):
    """Appends one JSON line per recognised event to `settings.events`."""

    _file: TextIO
    # Snakemake job id -> its benchmark file path, remembered from `job_info`
    # so `job_finished` can look the path up and read it once the job is done.
    _benchmarks: dict[int, str]

    def __post_init__(self) -> None:
        settings = self.settings
        if not isinstance(settings, LogHandlerSettings) or settings.events is None:
            msg = "logger-pypsa-app requires --logger-pypsa-app-events"
            raise ValueError(msg)
        events_path = Path(settings.events)
        events_path.parent.mkdir(parents=True, exist_ok=True)
        self._file = events_path.open("a", encoding="utf-8")
        self._benchmarks = {}

    def emit(self, record: LogRecord) -> None:
        event = getattr(record, "event", None)
        event_name = str(event) if event is not None else None
        if event_name not in EVENT_NAMES:
            return
        if event_name == "job_info":
            self._remember_benchmark(record)
        builder = _EVENT_BUILDERS.get(event_name)
        if builder is None:
            return
        payload = builder(record)
        self._write(record, event_name, payload)
        if event_name == "job_finished":
            self._emit_benchmark(record, payload.get("jobid"))

    def _remember_benchmark(self, record: LogRecord) -> None:
        jobid = _attr(record, "jobid")
        benchmark = _attr(record, "benchmark")
        if jobid is not None and benchmark:
            self._benchmarks[jobid] = str(benchmark)

    def _emit_benchmark(self, record: LogRecord, jobid: Any) -> None:
        if jobid is None:
            return
        benchmark_path = self._benchmarks.get(jobid)
        if not benchmark_path:
            return
        row = _parse_benchmark_row(Path(benchmark_path))
        if row is None:
            return
        self._write(record, "benchmark", {"jobid": jobid, **row})

    def _write(
        self, record: LogRecord, event_name: str, payload: dict[str, Any]
    ) -> None:
        line = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "event": event_name,
            **{key: _to_jsonsafe(value) for key, value in payload.items()},
        }
        self._file.write(json.dumps(line) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()
        super().close()

    @property
    def writes_to_stream(self) -> bool:
        return False

    @property
    def writes_to_file(self) -> bool:
        return False

    @property
    def has_filter(self) -> bool:
        return True

    @property
    def has_formatter(self) -> bool:
        return True

    @property
    def needs_rulegraph(self) -> bool:
        return True
