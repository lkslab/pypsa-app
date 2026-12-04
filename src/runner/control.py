"""The control-directory path contract every run's files live under.

One run's control directory, `<workdir>/.pypsa-app/runs/<job_id>`, holds the
wrapper script, its pid and exit code, the console log and the events JSONL
file, the git pin, a copy of the logger plugin, and a copy of a configfile
that lives elsewhere under `.pypsa-app`. Every path here is a pure
function of `workdir` and `job_id`, no lookup, no state kept outside the
directory itself.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePath, PurePosixPath
from typing import Literal

APP_DIR = ".pypsa-app"
RUNS_DIR = "runs"

RUN_SCRIPT = "run.sh"
PID_FILE = "pid"
EXIT_FILE = "exitcode"
REASON_FILE = "reason"
CONSOLE_LOG = "stdout.log"
EVENTS_LOG = "events.jsonl"
GIT_FILE = "git.json"
PLUGIN_DIR = "plugin"
STORAGE_PLUGIN_DIR = "storage-plugin"
HEARTBEAT_FILE = "heartbeat"
CANCELLED_FILE = "cancelled"
CONFIG_FILE = "config.yaml"
STORE_TOKEN_FILE = "store-token"  # noqa: S105 a file name
SNAPSHOT_DIR = "snapshot"
PROPOSAL_SCRIPT = "proposal.sh"
PROPOSAL_FILE = "proposal.json"
DELIVERED_FILE = "delivered.json"

Stream = Literal["console", "events"]

STREAM_FILES: dict[Stream, str] = {
    "console": CONSOLE_LOG,
    "events": EVENTS_LOG,
}

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_job_id(job_id: str) -> str:
    """Return `job_id` unchanged if it is safe to use as one path segment.

    Raises `ValueError` unless it matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`,
    starting with an alphanumeric, no `/`, at most 128 characters total, so
    `..` and absolute paths can never escape the run's control directory.
    """
    if not _JOB_ID_RE.fullmatch(job_id):
        msg = f"invalid job id: {job_id!r}"
        raise ValueError(msg)
    return job_id


def control_dir(workdir: str, job_id: str) -> PurePosixPath:
    """The control directory for one run, `<workdir>/.pypsa-app/runs/<job_id>`."""
    validate_job_id(job_id)
    return PurePosixPath(workdir) / APP_DIR / RUNS_DIR / job_id


def control_file(workdir: str, job_id: str, name: str) -> PurePosixPath:
    """One named file inside a run's control directory."""
    return control_dir(workdir, job_id) / name


def split_app_path(path: str) -> tuple[str, str] | None:
    """`path` split at its last `.pypsa-app` segment into `(workdir, rel)`.

    `rel` starts with `APP_DIR`. `None` when no segment is `.pypsa-app`.
    """
    parts = PurePosixPath(path).parts
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] == APP_DIR:
            workdir = str(PurePosixPath(*parts[:i])) if i else ""
            return workdir, "/".join(parts[i:])
    return None


def contained_path(root: str, path: str) -> str | None:
    """`path` resolved lexically against `root`, `None` if it leaves the root."""
    if ".." in PurePath(path).parts:
        return None
    root = posixpath.normpath(root)
    resolved = posixpath.normpath(posixpath.join(root, path))
    if resolved != root and not resolved.startswith(root.rstrip("/") + "/"):
        return None
    return resolved
