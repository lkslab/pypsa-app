"""The project root, the app-owned dir and the files the app keeps under it."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from pypsa_app.backend.errors import ConflictError, ErrorCode, UnprocessableError
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.record import (
    RECORD_SUFFIX,
    SUPPORTED_SOURCE_SUFFIXES,
    is_record_dir,
)
from runner.caching import SNAKEMAKE_CACHE_DIRNAME
from runner.control import APP_DIR

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)


class WorkflowNotReadyError(ConflictError):
    """A request needs the workflow checkout, which is not ready yet."""

    code = ErrorCode.WORKFLOW_NOT_READY

    def __init__(
        self, detail: str = "project has no workflow yet; clone one first"
    ) -> None:
        super().__init__(detail)


def project_dir(project: Project) -> Path:
    """The workdir root for a project. Pure path math, no I/O.

    A registered project resolves to its own directory, a provisioned one to the
    id-keyed dir under projects_path.
    """
    if project.path is not None:
        return Path(project.path)
    return settings.projects_path / str(project.id)


def pixi_store_dir() -> Path:
    """The local-mode pixi directory (not created here): package cache and
    shared environments, dot-prefixed like `snakemake_cache_dir`."""
    return settings.projects_path / ".pixi"


def snakemake_cache_dir() -> Path:
    """The app-wide snakemake cache root (not created here).

    Dot-prefixed, so it can't collide with a UUID-named project dir and never
    shows up in a listing.
    """
    return settings.projects_path / SNAKEMAKE_CACHE_DIRNAME


def is_checkout(path: Path) -> bool:
    """True when `path` holds a git checkout.

    Keyed on `.git/HEAD`, not `.git`, since a microVM tool call before the
    first clone leaves an empty `.git` behind as its read-only mountpoint
    (`runner.percall.vm.tool_volumes`).
    """
    return (path / ".git" / "HEAD").is_file()


def has_workflow(project: Project) -> bool:
    """True when the workflow checkout is ready to run from.

    A provisioned project also needs its sha, which a clone records last. A
    registered project never clones, so its checkout alone decides.
    """
    return is_checkout(project_dir(project)) and (
        project.path is not None or project.workflow_sha is not None
    )


def _is_empty_dir(path: Path) -> bool:
    return path.is_dir() and not any(path.iterdir())


def _holds_only_records(path: Path) -> bool:
    """Whether `path` holds only records and the network files they came from."""
    return path.is_dir() and all(
        (child.is_dir() and is_record_dir(child))
        or (child.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES and child.is_file())
        for child in path.iterdir()
    )


UPLOADS_DIR = "networks"


def dir_holds_only_app_dir(path: Path) -> bool:
    """True when `path` is absent or holds nothing but the app-owned dir.

    A provisioned project's `.pypsa-app/` container exists before its first
    clone, and an empty `.git` is a VM mountpoint (`is_checkout`) that `git
    init` fills in place, so both count as empty for cloning purposes. So does
    an upload folder holding only records and the network files they came from,
    which a clone lands beside.
    """
    if not path.is_dir():
        return True
    return all(
        child.name == APP_DIR
        or (child.name == ".git" and _is_empty_dir(child))
        or (child.name == UPLOADS_DIR and _holds_only_records(child))
        for child in path.iterdir()
    )


# The exclude lines. `.pypsa-app/` and `*.record/` are directory-anchored so they
# never match a file; the latter keeps converted networks out of a registered
# repo's status. `.script-*` hides the script runner's temp script/input/output files
# (`runner.percall.script_run.stream_script`), which live directly
# in the workdir rather than under `.pypsa-app/` since the VM mounts them by
# real path.
_EXCLUDE_LINES = (f"{APP_DIR}/", f"*{RECORD_SUFFIX}/", ".script-*")


def exclude_app_dir(path: Path, *, best_effort: bool = False) -> None:
    """Keep `.pypsa-app/` and the script runner's temp files out of the checkout's git
    status at `path`. Idempotent.

    Uses `.git/info/exclude` because `.gitignore` is the checkout's own tracked content.
    best_effort logs a write failure instead of raising, so a read-only `.git` costs a
    registered directory a dirty status line, not its registration.
    """
    info = path / ".git" / "info"
    exclude = info / "exclude"
    try:
        current = exclude.read_text() if exclude.exists() else ""
        existing = {line.strip() for line in current.splitlines()}
        missing = [line for line in _EXCLUDE_LINES if line not in existing]
        if not missing:
            return
        info.mkdir(parents=True, exist_ok=True)
        separator = "" if current == "" or current.endswith("\n") else "\n"
        with exclude.open("a") as handle:
            handle.write(separator + "".join(f"{line}\n" for line in missing))
    except OSError:
        if not best_effort:
            raise
        logger.warning("Could not write %s", exclude, exc_info=True)


def app_dir(project: Project) -> Path:
    """The app-owned dir inside the checkout. Pure path math, no I/O."""
    return project_dir(project) / APP_DIR


_IDENTITY_NAME = "project.json"


def read_project_identity(path: Path) -> uuid.UUID | None:
    """The project id the directory at `path` claims, if it claims a well-formed one."""
    identity = path / APP_DIR / _IDENTITY_NAME
    try:
        stored = json.loads(identity.read_text())["project_id"]
        return uuid.UUID(str(stored))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_project_identity(project: Project) -> None:
    """Stamp the directory with the project it belongs to, overwriting a stale id."""
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    (path / _IDENTITY_NAME).write_text(json.dumps({"project_id": str(project.id)}))


def ensure_app_dir(project: Project) -> Path:
    """Create the app-owned dir with its identity file and return it.

    Called eagerly by `services.projects.project.create_project` for a provisioned
    project, so the container exists the moment the row does, with no
    workflow checkout required.
    """
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    if not (path / _IDENTITY_NAME).exists():
        write_project_identity(project)
    return path


def session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """An agent session's dir under the app-owned tree. Pure path math, no I/O."""
    return app_dir(project) / "sessions" / str(session_id)


def create_session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """Create a session's dir and return it. No clone gate.

    The app-owned container (`ensure_app_dir`) exists from project creation,
    and a session works against it directly. Unlike a bundle run, a plain
    session never folds config into the workflow checkout, so it needs no
    clone first.
    """
    ensure_app_dir(project)
    path = session_dir(project, session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def session_file_path(project: Project, session_id: uuid.UUID, name: str) -> Path:
    """A file directly under an agent session's dir. Pure path math, no I/O.

    A `name` with a slash, `..` or a dot prefix is refused, so the result never
    leaves the session dir.
    """
    if "/" in name or ".." in name or name.startswith("."):
        msg = f"Invalid session file name: {name}"
        raise UnprocessableError(msg)
    return session_dir(project, session_id) / name


SESSION_RUNS_DIR = "runs"


def bundle_run_reldir(session_id: uuid.UUID, index: int) -> str:
    """The workdir-relative dir a bundle run's folded config writes to."""
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_RUNS_DIR}/{index}"


def bundle_run_dir(project: Project, session_id: uuid.UUID, index: int) -> Path:
    """Create and return one bundle run's dir under its session.

    Gated on the checkout, unlike `create_session_dir`, since a bundle run
    folds config into the workflow and genuinely needs it.
    """
    if not has_workflow(project):
        raise WorkflowNotReadyError
    sdir = create_session_dir(project, session_id)
    path = sdir / SESSION_RUNS_DIR / str(index)
    path.mkdir(parents=True, exist_ok=True)
    return path


def next_bundle_run_index(project: Project, session_id: uuid.UUID) -> int:
    """The next free bundle run index for a session, 1 when none exist yet,
    else the highest existing numeric dir name plus 1.
    """
    runs_dir = session_dir(project, session_id) / SESSION_RUNS_DIR
    if not runs_dir.is_dir():
        return 1
    indices = [
        int(p.name) for p in runs_dir.iterdir() if p.is_dir() and p.name.isdigit()
    ]
    return max(indices, default=0) + 1


MANIFEST_NAME = "manifest.json"

_BUNDLE_CONFIGFILE_RE = re.compile(
    rf"{re.escape(APP_DIR)}/sessions/[^/]+/{re.escape(SESSION_RUNS_DIR)}"
    r"/(\d+)/config\.yaml"
)


def bundle_run_file(
    project: Project, session_id: uuid.UUID, index: int, name: str
) -> Path:
    """One file in a bundle run's dir (see `bundle_run_dir`, which creates it)."""
    return bundle_run_dir(project, session_id, index) / name


def bundle_run_relfile(index: int, name: str) -> str:
    """A bundle run's file path, relative to its session dir."""
    return f"{SESSION_RUNS_DIR}/{index}/{name}"


def bundle_run_key(configfile: str) -> int | None:
    """The run index a bundle run's configfile encodes, `None` on any other shape."""
    match = _BUNDLE_CONFIGFILE_RE.fullmatch(configfile)
    return int(match.group(1)) if match else None


REPORTS_DIR = "reports"


def report_file_path(project: Project, report_id: uuid.UUID) -> Path:
    """The markdown file a report's body lives in. Pure path math, no I/O."""
    return app_dir(project) / REPORTS_DIR / f"{report_id}.md"


def _write_atomic(path: Path, text: str) -> None:
    """Write `text` to `path`, creating its parent dir.

    Written to a temp file in the same directory, then renamed over the target,
    so a reader never observes a partially written file and a crash mid-write
    leaves the previous content intact.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def write_report_file(project: Project, report_id: uuid.UUID, text: str) -> None:
    """Write a report's markdown body, creating the reports dir if needed.

    Atomic: written to a temp file in the same directory, then renamed over
    the target, so a reader never observes a partially written file and a
    crash mid-write leaves the previous body intact.
    """
    ensure_app_dir(project)
    _write_atomic(report_file_path(project, report_id), text)


def read_report_file(project: Project, report_id: uuid.UUID) -> str:
    """Read a report's markdown body back. A missing file self-heals to "".

    Greenfield: a row whose file went missing (a manual deletion, a restored
    database without its workdir) reads as an empty document rather than
    500ing the caller. Any other read failure (permissions, a directory where
    the file should be) is a real problem and surfaces instead of being
    swallowed into an empty read.
    """
    path = report_file_path(project, report_id)
    try:
        return path.read_text()
    except FileNotFoundError:
        logger.warning(
            "Report file missing, reading as empty", extra={"report_id": str(report_id)}
        )
        return ""


def delete_report_file(project: Project, report_id: uuid.UUID) -> None:
    """Remove a report's markdown file, tolerating one that never existed."""
    report_file_path(project, report_id).unlink(missing_ok=True)


def report_outputs_path(project: Project, report_id: uuid.UUID) -> Path:
    """The run sidecar a report's cell outputs live in. Pure path math, no I/O."""
    return app_dir(project) / REPORTS_DIR / f"{report_id}.outputs.json"


def read_report_outputs(
    project: Project, report_id: uuid.UUID
) -> dict[str, Any] | None:
    """The sidecar's parsed JSON, or ``None`` when no run has ever started.

    A sidecar that exists but fails to parse or decode (hand-edited, truncated
    by a crash mid-write outside the usual mkstemp-then-replace path) heals to
    ``None`` too, logged, rather than 500ing every route that reads it
    (`GET /outputs`, `start_run`'s carry-over) or blocking the reaper. Same
    for one that parses to something other than a JSON object -- a bare list
    or scalar is not a shape any writer here ever produces, so it heals the
    same way rather than blowing up on ``data["run"]`` downstream.
    """
    try:
        data = json.loads(report_outputs_path(project, report_id).read_text())
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.warning(
            "Report run sidecar is not valid JSON, treating as absent",
            extra={"report_id": str(report_id)},
        )
        return None
    if not isinstance(data, dict):
        logger.warning(
            "Report run sidecar is not a JSON object, treating as absent",
            extra={"report_id": str(report_id)},
        )
        return None
    return cast("dict[str, Any]", data)


def write_report_outputs(
    project: Project, report_id: uuid.UUID, data: Mapping[str, Any]
) -> None:
    """Write a report's run sidecar. Same mkstemp-then-replace atomicity as
    `write_report_file`, so a reader never observes a half-written run."""
    ensure_app_dir(project)
    _write_atomic(report_outputs_path(project, report_id), json.dumps(data))


def delete_report_outputs(project: Project, report_id: uuid.UUID) -> None:
    """Remove a report's run sidecar, tolerating one that never existed."""
    report_outputs_path(project, report_id).unlink(missing_ok=True)


def delete_project_dir(project: Project) -> None:
    """Remove the workdir tree, tolerating one that never existed.

    A registered directory belongs to the user, so deleting the project forgets
    it rather than touching anything inside it.
    """
    if project.path is not None:
        return
    shutil.rmtree(project_dir(project), ignore_errors=True)
