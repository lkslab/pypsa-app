"""Standalone Snakemake logger plugin, turns log records into JSONL events.

This module is copied into a run's control directory and imported by
Snakemake itself, running under the workflow's pixi environment rather than
the app's own interpreter, so it must stay importable on Python >= 3.12
with nothing beyond the standard library and
`snakemake_interface_logger_plugins` on the path. Do not import `pypsa_app`,
`runner` or anything else from this file.

Snakemake derives the plugin name from the module name (the
`snakemake_logger_plugin_` prefix stripped, underscores turned to dashes),
so this file registers as `pypsa-app` and its CLI flags are `--logger
pypsa-app --logger-pypsa-app-events <path>`.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO

from snakemake_interface_logger_plugins.base import LogHandlerBase
from snakemake_interface_logger_plugins.settings import LogHandlerSettingsBase

from .events import (
    EXTERNAL_JOBID,
    EXTERNAL_JOBID_MAX,
    SCHEMA_VERSION,
    Benchmark,
    Error,
    JobError,
    JobFinished,
    JobInfo,
    JobStarted,
    Progress,
    Rulegraph,
    Sacct,
    Section,
    WorkflowStarted,
    serialize,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from logging import LogRecord

# Failure evidence caps, see `_gather_evidence`.
TAIL_BYTES = 4096
MAX_EVIDENCE_FILES = 4
MAX_RULE_LOGS = 3
SACCT_TIMEOUT_SECONDS = 5.0
EVIDENCE_TIMEOUT_SECONDS = 15.0

SCHEDULER_LOG_DIRS = ("logs/slurm", ".snakemake/slurm_logs")


def _to_jsonsafe(value: object) -> Any:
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


def _ts(record: LogRecord) -> datetime:
    return datetime.fromtimestamp(record.created, tz=UTC)


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _workflow_started(record: LogRecord) -> WorkflowStarted:
    return WorkflowStarted(ts=_ts(record), schema_version=SCHEMA_VERSION)


def _rulegraph(record: LogRecord) -> Rulegraph:
    return Rulegraph(ts=_ts(record), rulegraph=_to_jsonsafe(_attr(record, "rulegraph")))


def _job_info(record: LogRecord) -> JobInfo:
    return JobInfo(
        ts=_ts(record),
        jobid=_attr(record, "jobid"),
        rule=str(_attr(record, "rule_name") or ""),
        wildcards=_to_jsonsafe(_attr(record, "wildcards")),
        resources=_to_jsonsafe(_attr(record, "resources")),
        threads=_attr(record, "threads"),
        shellcmd=_attr(record, "shellcmd"),
        log=[str(item) for item in _attr(record, "log") or []],
        benchmark=_text(_attr(record, "benchmark")),
        reason=_text(_attr(record, "reason")),
    )


def _job_started(record: LogRecord) -> JobStarted:
    return JobStarted(ts=_ts(record), jobs=list(_attr(record, "jobs") or []))


def _job_finished(record: LogRecord) -> JobFinished:
    return JobFinished(ts=_ts(record), jobid=_attr(record, "job_id"), cache=None)


def _external_jobid(aux: object) -> str | None:
    """The scheduler job id in `aux`, None unless it has the shape of one."""
    raw = aux.get("external_jobid") if isinstance(aux, dict) else None
    if raw is None:
        return None
    external_jobid = str(raw)
    if EXTERNAL_JOBID.fullmatch(external_jobid) and (
        len(external_jobid) <= EXTERNAL_JOBID_MAX
    ):
        return external_jobid
    return None


def _job_error(record: LogRecord) -> JobError:
    message = record.getMessage()
    rule_msg = _attr(record, "rule_msg")
    if rule_msg:
        message = f"{message} {rule_msg}"
    return JobError(
        ts=_ts(record),
        jobid=_attr(record, "jobid"),
        message=message,
        exception=None,
        traceback=None,
        log=[str(item) for item in _attr(record, "log") or []],
        external_jobid=_external_jobid(_attr(record, "aux")),
        sections=[],
        sacct=None,
    )


def _tail(path: Path) -> tuple[int, str] | None:
    """`(size, last TAIL_BYTES bytes)` of a regular file, None when unreadable."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        with path.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(0, size - TAIL_BYTES))
            data = handle.read(TAIL_BYTES)
    except OSError:
        return None
    return size, data.decode("utf-8", errors="replace")


def _relative(raw: str, cwd: Path) -> str | None:
    """`raw` as a cwd-relative path, None when outside the cwd.

    The path keeps the name the rule declared: it is stripped of `cwd`, then of
    the real cwd, lexically. Only an absolute path reaching the cwd another way
    falls back to resolving symlinks.
    """
    absolute = Path(os.path.normpath(cwd / raw))
    try:
        return absolute.relative_to(cwd).as_posix()
    except ValueError:
        pass
    if not Path(raw).is_absolute():
        return None
    real_cwd = Path(os.path.realpath(cwd))
    try:
        return absolute.relative_to(real_cwd).as_posix()
    except ValueError:
        pass
    try:
        return Path(os.path.realpath(raw)).relative_to(real_cwd).as_posix()
    except (ValueError, OSError):
        return None


def _add_section(
    sections: list[Section],
    kind: Literal["rule-log", "scheduler-log"],
    relative: str,
    cwd: Path,
) -> None:
    read = _tail(cwd / relative)
    if read is not None:
        size, tail = read
        sections.append(Section(kind=kind, path=relative, size=size, tail=tail))


def _sacct(external_jobid: str) -> Sacct | None:
    try:
        result = subprocess.run(  # noqa: S603
            [  # noqa: S607 sacct comes from the cluster PATH
                "sacct",
                "-j",
                external_jobid,
                "-X",
                "-n",
                "-P",
                "-o",
                "State,ExitCode,Reason",
            ],
            timeout=SACCT_TIMEOUT_SECONDS,
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 3 or not parts[0]:  # noqa: PLR2004 State, ExitCode, Reason
            return None
        return Sacct(
            state=parts[0], exit_code=parts[1] or None, reason=parts[2] or None
        )
    return None


def _gather(
    log: list[str],
    external_jobid: str | None,
    sections: list[Section],
    sacct: list[Sacct],
) -> None:
    """Fill `sections` and `sacct` in place, so a caller that stops
    waiting still sees whatever finished."""
    cwd = Path.cwd()
    listed: list[str] = []
    for raw in log:
        relative = _relative(raw, cwd)
        if relative is None or relative in listed:
            continue
        listed.append(relative)
    for relative in listed[:MAX_RULE_LOGS]:
        _add_section(sections, "rule-log", relative, cwd)
    if external_jobid is None:
        return
    verdict = _sacct(external_jobid)
    if verdict is not None:
        sacct.append(verdict)
    emitted = {section.path for section in sections}
    number = re.compile(rf"(?<![0-9]){re.escape(external_jobid)}(?![0-9])")
    for directory in SCHEDULER_LOG_DIRS:
        if len(sections) >= MAX_EVIDENCE_FILES:
            return
        try:
            _scan_scheduler_logs(cwd, directory, number, emitted, sections)
        except OSError:
            continue


def _scan_scheduler_logs(
    cwd: Path,
    directory: str,
    number: re.Pattern[str],
    emitted: set[str],
    sections: list[Section],
) -> None:
    """Add sections for files under `directory` whose name carries the id,
    in sorted order, stopping at `MAX_EVIDENCE_FILES`."""
    for base, dirs, files in os.walk(cwd / directory):
        dirs.sort()
        for name in sorted(files):
            if len(sections) >= MAX_EVIDENCE_FILES:
                return
            if not number.search(name):
                continue
            relative = (Path(base) / name).relative_to(cwd).as_posix()
            if relative in emitted:
                continue
            emitted.add(relative)
            _add_section(sections, "scheduler-log", relative, cwd)


def _gather_evidence(event: JobError) -> JobError:
    """`event` with the `sections` and `sacct` its failure left behind.

    Runs in a daemon thread joined for `EVIDENCE_TIMEOUT_SECONDS`, so a hung
    filesystem or scheduler costs the evidence, never the run.
    """
    sections: list[Section] = []
    sacct: list[Sacct] = []

    def work() -> None:
        try:
            _gather(event.log, event.external_jobid, sections, sacct)
        except Exception:  # noqa: BLE001 gathering is best-effort
            return

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(EVIDENCE_TIMEOUT_SECONDS)
    return replace(event, sections=list(sections), sacct=sacct[0] if sacct else None)


def _progress(record: LogRecord) -> Progress:
    return Progress(
        ts=_ts(record), done=_attr(record, "done"), total=_attr(record, "total")
    )


def _error(record: LogRecord) -> Error:
    message = record.getMessage()
    return Error(
        ts=_ts(record),
        message=message,
        exception=exception_line(message) or _text(_attr(record, "exception")),
    )


_FRAME_LINE = re.compile(r'File "[^"]*", line \d+')
_ERROR_HEADER = re.compile(r'(\w+)(?: in rule \S+)?(?: in file "[^"]*", line \d+)?[:.]')


def exception_line(text: str | None) -> str | None:
    """The `Class: message` line of a Snakemake-logged error, or None."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return None
    first = lines[0]
    if first.startswith("Traceback"):
        return lines[-1]
    # `format_error` shape: `Class[ in rule R][ in file "F", line N]:`, the
    # message, then frame lines, so the last line is a frame, not the cause.
    header = _ERROR_HEADER.fullmatch(first)
    if header is None:
        return first
    name = header.group(1)
    # A wrapper header (`RuleException:`) over the cause's own header.
    if first.endswith(":") and len(lines) > 1 and _ERROR_HEADER.fullmatch(lines[1]):
        return exception_line("\n".join(lines[1:]))
    if first.endswith(":") and len(lines) > 1 and not _FRAME_LINE.match(lines[1]):
        return f"{name}: {lines[1]}"
    return name


def _paired_exception(message: str, exception: str | None) -> dict[str, Any]:
    """The `exception` line and `traceback` a paired `job_error` gains.

    A shell rule's non-zero exit logs a frameless `format_error` block, which
    is no traceback, so the job falls back to its log instead.
    """
    paired: dict[str, Any] = {"exception": exception}
    if message.lstrip().startswith("Traceback") or _FRAME_LINE.search(message):
        paired["traceback"] = message
    return paired


# The five benchmark metrics this plugin extracts from a job's TSV file,
# named after the `benchmark` event's own JSON fields.
_BENCHMARK_FIELDS = ("s", "max_rss", "cpu_time", "io_in", "io_out")


def _parse_benchmark_row(path: Path) -> dict[str, Any] | None:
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


# Snakemake's `_IOFile.touch()` drops this file into a recreated `directory()`
# output after a cache fetch. `_cache_ctime` skips it when picking the first
# sorted entry, since `.` sorts before every real entry.
_SNAKEMAKE_TIMESTAMP = ".snakemake_timestamp"


def _cache_ctime(output: str, cache_root: Path) -> float | None:
    """The ctime of `output`'s cache file, or None when it isn't cached.

    A `directory()` output resolves to its first sorted entry, since a hit
    recreates the directory with per-entry symlinks.
    """
    try:
        path = Path(output)
        if path.is_dir() and not path.is_symlink():
            entries = sorted(
                entry for entry in path.iterdir() if entry.name != _SNAKEMAKE_TIMESTAMP
            )
            if not entries:
                return None
            path = entries[0]
        if not path.is_symlink():
            return None
        real = Path(os.path.realpath(path))
        if not real.is_relative_to(cache_root):
            return None
        return path.stat().st_ctime
    except OSError:
        return None


_EVENT_BUILDERS: dict[str, Callable[[LogRecord], Any]] = {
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
    """CLI settings for the `pypsa-app` logger plugin: the events path and the
    output-cache directory, when the run has one."""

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
    cache_root: str | None = field(
        default=None,
        metadata={
            "help": "Output-cache directory a cache hit or store must land under.",
            "type": str,
        },
    )


class LogHandler(LogHandlerBase):
    """Appends one JSON line per recognised event to `settings.events`."""

    _file: TextIO
    _events_path: Path
    # Snakemake job id -> its benchmark file path, remembered from `job_info`
    # so `job_finished` can look the path up and read it once the job is done.
    _benchmarks: dict[int, str]
    # Snakemake job id -> its `output` paths, remembered from `job_info` so
    # `job_finished` can classify the cache outcome from the first one.
    _outputs: dict[int, list[str]]
    # Snakemake job id -> the events-file mtime at `job_started`, the
    # reference `_classify` compares a cache file's ctime against.
    _started: dict[int, float]
    # The output-cache directory a hit or store must land under, or None
    # when the run has no cache configured.
    _cache_root: Path | None
    # Originating thread id -> its last `error` event's (message, exception line),
    # keyed by `record.thread` since `emit` runs in Snakemake's QueueListener
    # thread, where a thread-local would merge every job's errors.
    _pending_errors: dict[int | None, tuple[str, str | None]]

    def __post_init__(self) -> None:
        settings = self.settings
        if not isinstance(settings, LogHandlerSettings) or settings.events is None:
            msg = "logger-pypsa-app requires --logger-pypsa-app-events"
            raise ValueError(msg)
        self._events_path = Path(settings.events)
        self._events_path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self._events_path.open("a", encoding="utf-8")
        self._benchmarks = {}
        self._outputs = {}
        self._started = {}
        self._pending_errors = {}
        self._cache_root = (
            Path(settings.cache_root).resolve() if settings.cache_root else None
        )

    def emit(self, record: LogRecord) -> None:
        event = getattr(record, "event", None)
        event_name = str(event) if event is not None else None
        if event_name not in EVENT_NAMES:
            return
        if event_name == "job_info":
            self._remember_benchmark(record)
            self._remember_output(record)
        builder = _EVENT_BUILDERS.get(event_name)
        if builder is None:
            return
        built = builder(record)
        pending = self._pending_errors.pop(record.thread, None)
        if isinstance(built, Error):
            self._pending_errors[record.thread] = (built.message, built.exception)
        elif isinstance(built, JobError):
            if pending is not None:
                built = replace(built, **_paired_exception(*pending))
            with contextlib.suppress(Exception):  # the event must still be written
                built = _gather_evidence(built)
        elif isinstance(built, JobFinished):
            built = replace(built, cache=self._classify(built.jobid))
        self._write(built)
        if isinstance(built, JobStarted):
            self._remember_started(built)
        elif isinstance(built, JobFinished):
            self._outputs.pop(built.jobid, None)
            self._started.pop(built.jobid, None)
            self._emit_benchmark(built)

    def _remember_benchmark(self, record: LogRecord) -> None:
        jobid = _attr(record, "jobid")
        benchmark = _attr(record, "benchmark")
        if jobid is not None and benchmark:
            self._benchmarks[jobid] = str(benchmark)

    def _remember_output(self, record: LogRecord) -> None:
        jobid = _attr(record, "jobid")
        output = _attr(record, "output")
        if jobid is not None and output:
            self._outputs[jobid] = [str(item) for item in output]

    def _remember_started(self, event: JobStarted) -> None:
        try:
            reference = self._events_path.stat().st_mtime
        except OSError:
            reference = time.time()
        for jobid in event.jobs:
            self._started[jobid] = reference

    def _classify(self, jobid: Any) -> Literal["hit", "stored"] | None:
        """Classify one job's cache outcome from its first output path.

        A hit's cache file predates `_started[jobid]` (fetched by symlink,
        never touched). A store's postdates it (moved into the cache and
        chmod'd during the job).
        """
        if self._cache_root is None:
            return None
        outputs = self._outputs.get(jobid)
        reference = self._started.get(jobid)
        if not outputs or reference is None:
            return None
        ctime = _cache_ctime(outputs[0], self._cache_root)
        if ctime is None:
            return None
        return "hit" if ctime < reference else "stored"

    def _emit_benchmark(self, event: JobFinished) -> None:
        benchmark_path = self._benchmarks.get(event.jobid)
        if not benchmark_path:
            return
        row = _parse_benchmark_row(Path(benchmark_path))
        if row is None:
            return
        self._write(Benchmark(ts=event.ts, jobid=event.jobid, **row))

    def _write(self, event: object) -> None:
        self._file.write(serialize(event) + "\n")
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
