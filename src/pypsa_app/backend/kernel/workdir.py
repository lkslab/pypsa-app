"""Project workdir store, the one module that owns workdir paths.

The workdir is the workflow git checkout itself, with repo content at the root
and app-owned state under a git-excluded `.pypsa-app/` inside it. A provisioned
project's workdir sits under `projects_path/{id}`. A registered one *is* the
directory the user handed us, carried on `Project.path`. Callers hand in a
project plus a workdir-relative key and get resolution, listing and writes.
The network scan (`scan_networks`), the conversion state file and the
placement of records next to their sources live here too, since they are all
workdir paths, as is the staging of an upload before its conversion. Nothing
else in pypsa-app may touch workdir paths.
"""

from __future__ import annotations

import contextlib
import fcntl
import itertools
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

import sqlalchemy as sa
from pydantic import BaseModel, TypeAdapter

from pypsa_app.backend.errors import DomainError, ErrorCode, NotFoundError
from pypsa_app.backend.kernel.guest_stat import (
    guest_symlink_target,
    read_guest_stat,
)
from pypsa_app.backend.kernel.layout import (
    LAYOUT_FILE,
    WorkflowLayout,
    WorkflowLayoutError,
    parse_layout,
)
from pypsa_app.backend.kernel.record import (
    RECORD_SUFFIX,
    SUPPORTED_SOURCE_SUFFIXES,
    ConversionStamp,
    is_record_dir,
    read_stamp,
    record_version,
)
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.uploads import stream_to_file_with_limit
from pypsa_app.backend.utils.validation import InvalidPathError, validate_path
from runner.control import APP_DIR

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)


class WorkdirEntry(NamedTuple):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None


class WorkflowNotReadyError(DomainError):
    """A request needs the workflow checkout, which is not ready yet."""

    status_code = 409
    code = ErrorCode.WORKFLOW_NOT_READY

    def __init__(
        self, detail: str = "project has no workflow yet; clone one first"
    ) -> None:
        super().__init__(detail)


def run_label(run: Run) -> str:
    """A client-safe name for a run: its configfile, never an absolute path.

    A registered project stores its directory in ``Run.workflow``, so an
    absolute value falls back to a neutral label.
    """
    if run.configfile:
        return run.configfile
    if run.workflow.startswith("/"):
        return "workflow"
    return run.workflow


class RunInProgressError(DomainError):
    """A workdir write was refused while a run is live on the project."""

    status_code = 409
    code = ErrorCode.RUN_IN_PROGRESS

    def __init__(self, run: Run) -> None:
        self.run_id = run.id
        super().__init__(
            f"run {run.id} ({run_label(run)}) is {run.status.value} "
            "on this project; workdir edits are refused until it finishes "
            "or is cancelled"
        )

    def body(self) -> dict[str, Any]:
        """The base body plus the blocking run's id."""
        return {**super().body(), "run_id": str(self.run_id)}


def live_run(db: Session, project: Project) -> Run | None:
    """The oldest QUEUED or RUNNING run on the project, if any."""
    return db.scalars(
        sa.select(Run)
        .where(
            Run.project_id == project.id,
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
        .order_by(Run.created_at.asc())
        .limit(1)
    ).first()


def require_workdir_writable(db: Session, project: Project) -> None:
    """Refuse a workdir write while a run is live on the project."""
    run = live_run(db, project)
    if run is not None:
        raise RunInProgressError(run)


def project_dir(project: Project) -> Path:
    """The workdir root for a project. Pure path math, no I/O.

    A registered project resolves to its own directory, a provisioned one to the
    id-keyed dir under projects_path.
    """
    if project.path is not None:
        return Path(project.path)
    return settings.projects_path / str(project.id)


def under_projects_root(path: Path) -> bool:
    """True when the resolved path sits inside the provisioned-projects root."""
    return path.resolve().is_relative_to(settings.projects_path.resolve())


SNAKEMAKE_CACHE_DIR = ".snakemake-cache"


def snakemake_cache_dir() -> Path:
    """The app-wide snakemake cache root (not created here).

    Dot-prefixed, so it can't collide with a UUID-named project dir and never
    shows up in a listing.
    """
    return settings.projects_path / SNAKEMAKE_CACHE_DIR


def is_checkout(path: Path) -> bool:
    """True when `path` holds a git checkout.

    Keyed on `.git/HEAD`, not `.git`, since a microVM tool call before the
    first clone leaves an empty `.git` behind as its read-only mountpoint
    (`runner.percall.vm.tool_volumes`).
    """
    return (path / ".git" / "HEAD").is_file()


def read_workflow_layout(project: Project) -> WorkflowLayout | None:
    """The checkout's ``pypsa-app.yaml`` parsed, None when it declares none.

    The file resolves through the same guard as every other workdir read, so a
    symlink out of the checkout is refused, never followed. Raises
    ``WorkflowLayoutError`` on a malformed or unreadable file.
    """
    if not os.path.lexists(project_dir(project) / LAYOUT_FILE):
        return None
    try:
        path = resolve_workdir_file(project, LAYOUT_FILE)
    except InvalidPathError as e:
        msg = f"{LAYOUT_FILE} must be a regular file inside the workflow"
        raise WorkflowLayoutError(msg) from e
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as e:
        msg = f"{LAYOUT_FILE} is not valid UTF-8"
        raise WorkflowLayoutError(msg) from e
    except OSError as e:
        msg = f"{LAYOUT_FILE} cannot be read"
        raise WorkflowLayoutError(msg) from e
    return parse_layout(text)


def has_workflow(project: Project) -> bool:
    """True when the workflow checkout is ready to run from.

    A provisioned project also needs its sha, which a clone records last. A
    registered project never clones, so its checkout alone decides.
    """
    return is_checkout(project_dir(project)) and (
        project.path is not None or project.workflow_sha is not None
    )


def is_plain_relative(rel: str) -> bool:
    """The one path rule for caller-supplied relative keys: non-empty, not
    absolute, no `..` and no dot-prefixed segment."""
    pure = PurePosixPath(rel)
    if not pure.parts or pure.is_absolute():
        return False
    return not any(part == ".." or part.startswith(".") for part in pure.parts)


def workflow_has_file(project: Project, rel: str) -> bool:
    """Whether the workflow checkout holds `rel` (a checkout-relative path).

    `rel` is validated like a submission file: no absolute path, `..` or
    dot-prefixed segment; an invalid one is simply not a file of the checkout.
    """
    if not is_plain_relative(rel):
        return False
    return (project_dir(project) / PurePosixPath(rel)).exists()


def _is_empty_dir(path: Path) -> bool:
    return path.is_dir() and not any(path.iterdir())


def _holds_only_records(path: Path) -> bool:
    """Whether `path` holds only records and the network files they came from."""
    return path.is_dir() and all(
        (child.is_dir() and is_record_dir(child))
        or (child.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES and child.is_file())
        for child in path.iterdir()
    )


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
# (`runner.percall.script_run.run_script`/`stream_script`), which live directly
# in the workdir rather than under `.pypsa-app/` since the VM mounts them by
# real path.
_EXCLUDE_LINES = (f"{APP_DIR}/", f"*{RECORD_SUFFIX}/", ".script-*")


def exclude_app_dir(path: Path, *, best_effort: bool = False) -> None:
    """Keep `.pypsa-app/` and the figure runner's temp files out of the
    checkout's git status at `path`. Idempotent.

    `.git/info/exclude` rather than `.gitignore`, because the ignore file is the
    checkout's own tracked content and this is the app's business alone. The one
    shared write path for a fresh clone (`workflow.clone_workflow`), a
    registered directory (`project_registry.register_project_dir`), and a run's
    prepared workdir (`tasks/run_flow.py`'s `prepare` task).

    best_effort swallows a write failure (logged instead) rather than raising:
    for a registered directory a read-only `.git` costs the user a dirty status
    line, not a failed registration or run.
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


def ensure_app_dir(project: Project) -> Path:
    """Create the app-owned dir with its identity file and return it.

    Called eagerly by `services.projects.project.create_project` for a provisioned
    project, so the container exists the moment the row does, with no
    workflow checkout required.
    """
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    identity = path / "project.json"
    if not identity.exists():
        identity.write_text(json.dumps({"project_id": str(project.id)}))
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


SESSION_RUNS_DIR = "runs"

# Files a session's agents author for the workflow to read: the sources of a
# bundle's `data` changes, staged into the submission's dir at submit.
# Hidden from the workdir file API (under the dot-prefixed app dir).
SESSION_FILES_DIR = "files"


def session_files_dir(project: Project, session_id: uuid.UUID) -> Path:
    """The dir a session's authored files live in. Pure path math, no I/O."""
    return session_dir(project, session_id) / SESSION_FILES_DIR


def session_file_path(project: Project, session_id: uuid.UUID, rel_path: str) -> Path:
    """Resolve a session-relative file key inside the session's files dir.

    Refuses absolute keys, `..` and dot-prefixed segments up front, then the
    resolved parent has to sit inside the files dir (a symlink planted there
    cannot point out). Existence is the caller's question.
    """
    if not is_plain_relative(rel_path):
        raise InvalidPathError(422, f"not a session-relative file: {rel_path!r}")
    files = session_files_dir(project, session_id)
    candidate = files / rel_path
    validate_path(candidate.parent, base_dir=files, must_exist=False)
    return candidate


# The files one submission writes next to its manifest: the folded base
# config snakemake reads through --configfile, and the scenarios file it
# names under run.scenarios.file, both workdir-relative.
SUBMISSION_CONFIG = "config.yaml"
SUBMISSION_SCENARIOS = "scenarios.yaml"
MANIFEST_NAME = "manifest.json"


def submission_reldir(session_id: uuid.UUID, submission: int) -> str:
    """The workdir-relative dir one bundle submission's files live under."""
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_RUNS_DIR}/{submission}"


def submission_prefix(session_id: uuid.UUID, submission: int) -> str:
    """The `run.prefix` namespacing one submission's outputs and resources."""
    return f"sessions/{session_id}/{SESSION_RUNS_DIR}/{submission}"


def submission_file_relpath(session_id: uuid.UUID, submission: int, name: str) -> str:
    """The workdir-relative path of one file in a submission's dir."""
    return f"{submission_reldir(session_id, submission)}/{name}"


_BUNDLE_CONFIGFILE_RE = re.compile(
    rf"{re.escape(APP_DIR)}/sessions/[^/]+/{re.escape(SESSION_RUNS_DIR)}"
    rf"/(\d+)/{re.escape(SUBMISSION_CONFIG)}"
)


@dataclass(frozen=True)
class BundleRunKey:
    """Which submission a bundle run belongs to, as its configfile path
    encodes it. The scenarios live in the submission's manifest."""

    submission: int


def bundle_run_key(configfile: str) -> BundleRunKey | None:
    """The submission a bundle run's configfile encodes, `None` on any other
    shape. A bundle run is a `run.scenarios` submission."""
    match = _BUNDLE_CONFIGFILE_RE.fullmatch(configfile)
    if match is None:
        return None
    return BundleRunKey(submission=int(match.group(1)))


def submission_dir(project: Project, session_id: uuid.UUID, submission: int) -> Path:
    """Create and return one submission's dir under its session.

    Gated on the checkout, unlike `create_session_dir`, since a bundle run
    folds config into the workflow and genuinely needs it.
    """
    if not has_workflow(project):
        raise WorkflowNotReadyError
    sdir = create_session_dir(project, session_id)
    path = sdir / SESSION_RUNS_DIR / str(submission)
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_submission_file(
    project: Project,
    session_id: uuid.UUID,
    submission: int,
    rel: str,
    content: str,
) -> Path:
    """Write one staged file into a submission's dir, creating parents.

    `rel` is validated like a session file key: no absolute path, `..` or
    dot-prefixed segment, and the resolved parent stays inside the dir.
    """
    if not is_plain_relative(rel):
        raise InvalidPathError(422, f"not a submission-relative file: {rel!r}")
    base = session_dir(project, session_id) / SESSION_RUNS_DIR / str(submission)
    target = base / rel
    # Validate the unresolved parent first, so a symlink planted in the dir
    # is refused before mkdir creates anything through it.
    validate_path(target.parent, base_dir=base, must_exist=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    validate_path(target.parent, base_dir=base, must_exist=False)
    target.write_text(content)
    return target


def next_submission_index(project: Project, session_id: uuid.UUID) -> int:
    """The next free submission index for a session, 1 when none exist yet,
    else the highest existing numeric dir name plus 1.
    """
    runs_dir = session_dir(project, session_id) / SESSION_RUNS_DIR
    if not runs_dir.is_dir():
        return 1
    indices = [
        int(p.name) for p in runs_dir.iterdir() if p.is_dir() and p.name.isdigit()
    ]
    return max(indices, default=0) + 1


REPORTS_DIR = "reports"


def report_file_path(project: Project, report_id: uuid.UUID) -> Path:
    """The markdown file a report's body lives in. Pure path math, no I/O."""
    return app_dir(project) / REPORTS_DIR / f"{report_id}.md"


def write_report_file(project: Project, report_id: uuid.UUID, text: str) -> None:
    """Write a report's markdown body, creating the reports dir if needed.

    Atomic: written to a temp file in the same directory, then renamed over
    the target, so a reader never observes a partially written file and a
    crash mid-write leaves the previous body intact.
    """
    ensure_app_dir(project)
    path = report_file_path(project, report_id)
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
    path = report_outputs_path(project, report_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def delete_report_outputs(project: Project, report_id: uuid.UUID) -> None:
    """Remove a report's run sidecar, tolerating one that never existed."""
    report_outputs_path(project, report_id).unlink(missing_ok=True)


PROJECT_FIGURES_DIR = "figures"

# 32 lowercase hex chars, no suffix, distinct from the session-figure
# grammar in `services/agent/figures.py`, which carries a media-type suffix.
# Anchors are redundant under fullmatch below, so the pattern skips them.
PROJECT_FIGURE_ID_RE = re.compile(r"[0-9a-f]{32}")


def project_figures_root(project: Project) -> Path:
    """The `.pypsa-app/figures` dir holding every bundle. Pure path math, not
    checked for existence."""
    return app_dir(project) / PROJECT_FIGURES_DIR


def project_figure_dir(project: Project, figure_id: str) -> Path:
    """The bundle dir a `figure_id` names, validated but not checked for
    existence. The id's grammar is the only check made here; a bundle's
    contents are validated on write instead (`services/figures/bundles.py`).
    """
    if not PROJECT_FIGURE_ID_RE.fullmatch(figure_id):
        msg = "Figure not found"
        raise InvalidPathError(404, msg)
    return app_dir(project) / PROJECT_FIGURES_DIR / figure_id


def project_figure_json_path(project: Project, figure_id: str) -> Path:
    """The bundle figure.json path a `figure_id` names, validated but not
    checked for existence.
    """
    return project_figure_file_path(project, figure_id, "figure.json")


def write_project_figure_bundle(
    project: Project, figure_id: str, files: Mapping[str, bytes]
) -> None:
    """Write a bundle's files atomically.

    Written into a sibling `<id>.<hex>.tmp` dir first, then `os.replace`d onto
    the bundle dir, so a bundle is never half-written and replacing an
    existing one is atomic (a reader never observes a half-swapped directory).
    """
    dest = project_figure_dir(project, figure_id)
    ensure_app_dir(project)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f"{figure_id}.{uuid.uuid4().hex}.tmp"
    tmp.mkdir()
    try:
        for name, data in files.items():
            (tmp / name).write_bytes(data)
        if dest.exists():
            # A plain rename cannot swap onto a non-empty directory, so a
            # bundle that already has files in it is moved aside first, then
            # removed once the new one is in place. If the second rename
            # fails, the old dir is moved back rather than left stranded, so
            # a bundle is never lost to a mid-swap crash.
            old = dest.parent / f"{figure_id}.{uuid.uuid4().hex}.old.tmp"
            dest.replace(old)
            try:
                tmp.replace(dest)
            except Exception:
                old.replace(dest)
                raise
            shutil.rmtree(old, ignore_errors=True)
        else:
            tmp.replace(dest)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def project_figure_file_path(project: Project, figure_id: str, name: str) -> Path:
    """One file's path inside a bundle, validated but not checked for existence."""
    return project_figure_dir(project, figure_id) / name


def read_project_figure_file(project: Project, figure_id: str, name: str) -> bytes:
    """Read one file out of a bundle. 404s the same as a malformed id when
    the bundle or the named file inside it does not exist.
    """
    path = project_figure_file_path(project, figure_id, name)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        msg = "Figure not found"
        raise InvalidPathError(404, msg) from None


def delete_project_figure(project: Project, figure_id: str) -> None:
    """Remove a bundle dir, tolerating one that never existed."""
    shutil.rmtree(project_figure_dir(project, figure_id), ignore_errors=True)


def delete_project_dir(project: Project) -> None:
    """Remove the workdir tree, tolerating one that never existed.

    A registered directory belongs to the user, so deleting the project forgets
    it rather than touching anything inside it.
    """
    if project.path is not None:
        return
    shutil.rmtree(project_dir(project), ignore_errors=True)


def _resolve_guest_target(leaf: Path, raw_target: str) -> Path:
    """Resolve a pseudo-symlink's recorded target text against its own dir.

    Pure path math. An absolute target is used as-is, a relative one is joined
    onto the pseudo-link's own parent, mirroring how a real symlink's relative
    target resolves. No existence or containment check here.
    """
    target_path = Path(raw_target)
    joined = target_path if target_path.is_absolute() else leaf.parent / target_path
    return joined.resolve()


def _is_pseudo_symlink_terminus(path: Path) -> bool:
    """Whether `path` is a target `_resolve_pseudo_symlink` may terminate at.

    Only a plain, existing regular file qualifies: a directory or a target
    that is itself a pseudo-symlink is refused instead of followed, so a
    pseudo-symlink resolves at most one hop deep. No multi-hop chains.
    """
    if not path.is_file():
        return False
    return guest_symlink_target(path) is None


def _resolve_pseudo_symlink(
    root: Path, leaf: Path, raw_target: str, *, must_exist: bool
) -> Path:
    """Resolve a guest-written pseudo-symlink at leaf to its target.

    Checked against the same two containments a real link gets, the shared
    snakemake cache or back inside root itself (re-checked for a dot-hidden
    segment, since unlike a real symlink this never gets a free
    `Path.resolve()` follow-through). A target that is itself a directory or
    another pseudo-symlink refuses the same way a dangling link does — see
    `_is_pseudo_symlink_terminus`. Anything else 404s too.
    """
    target = _resolve_guest_target(leaf, raw_target)
    cache_root = snakemake_cache_dir().resolve()
    if target.is_relative_to(cache_root):
        if must_exist and not _is_pseudo_symlink_terminus(target):
            raise InvalidPathError(404, f"File not found: {leaf.name}")
        return target

    root_resolved = root.resolve()
    if target.is_relative_to(root_resolved):
        hidden = target.relative_to(root_resolved).parts
        if not any(part.startswith(".") for part in hidden) and (
            not must_exist or _is_pseudo_symlink_terminus(target)
        ):
            return target

    raise InvalidPathError(404, f"File not found: {leaf.name}")


def _resolve_visible(root: Path, rel_path: str, *, must_exist: bool) -> Path:
    """Resolve a key inside root, refusing escapes and dot-prefixed segments.

    The key is checked lexically (no ".." or dot-prefixed segment) and its
    parent must resolve inside root. Checking the key, not the resolved target,
    is what lets the one sanctioned symlink through: a leaf pointing into
    `snakemake_cache_dir()` returns its resolved target (not the live link, so a
    post-check symlink flip can't retarget a later open). Every other symlink is
    resolved and re-checked, so an alias resolving onto a dot segment (`.git`,
    `.pypsa-app`) is refused like a direct dot-prefixed key. A guest-written
    pseudo-symlink (a run microVM's file layer records a guest symlink as a
    regular file carrying an xattr, never a real symlink) gets the same
    treatment as the one sanctioned case, checked against both containments.
    """
    candidate = root / rel_path
    if rel_path in ("", "."):
        return validate_path(candidate, base_dir=root, must_exist=must_exist)

    parts = Path(rel_path).parts
    if any(part == ".." for part in parts):
        raise InvalidPathError(403, "Access denied: Path outside allowed directory")
    validate_path(candidate.parent, base_dir=root, must_exist=False)
    if any(part.startswith(".") for part in parts):
        raise InvalidPathError(404, f"File not found: {candidate.name}")

    leaf = candidate.parent.resolve() / candidate.name
    if leaf.is_symlink():
        target = leaf.resolve()
        if target.is_relative_to(snakemake_cache_dir().resolve()):
            if must_exist and not target.exists():
                raise InvalidPathError(404, f"File not found: {leaf.name}")
            return target
    else:
        raw_target = guest_symlink_target(leaf)
        if raw_target is not None:
            return _resolve_pseudo_symlink(
                root, leaf, raw_target, must_exist=must_exist
            )

    path = validate_path(candidate, base_dir=root, must_exist=must_exist)
    hidden = path.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in hidden):
        raise InvalidPathError(404, f"File not found: {path.name}")
    return path


def _entry_size(root: Path, child: os.DirEntry[str]) -> int:
    """A listed file's reported size, following a pseudo-symlink to its target.

    A real symlink's size comes through `child.stat()` already. A
    pseudo-symlink is a regular file to the filesystem, so its target needs
    its own lookup through the same containment `_resolve_pseudo_symlink`
    enforces, so a listing can't become a metadata oracle for a
    guest-controlled target string. Returns `0` when that containment check
    refuses, the same as a missing target.
    """
    leaf = Path(child.path)
    raw_target = guest_symlink_target(leaf)
    if raw_target is None:
        return child.stat().st_size
    try:
        target = _resolve_pseudo_symlink(root, leaf, raw_target, must_exist=True)
    except (InvalidPathError, OSError):
        return 0
    try:
        return target.stat().st_size
    except OSError:
        return 0


def list_workdir(project: Project, rel_path: str = "") -> list[WorkdirEntry]:
    """The direct children of one workdir directory, dirs first.

    Dot-prefixed names stay hidden (.git, .snakemake, .pypsa-app); escapes and
    dot segments 404 as in file resolution. Children are keyed on the request
    path, not the resolved target: a `directory()` cache hit resolves outside
    root, so relative-to-root math on the target would raise.
    """
    root = project_dir(project)
    if rel_path == "" and not root.is_dir():
        return []
    target = _resolve_visible(root, rel_path, must_exist=True)
    if not target.is_dir():
        raise InvalidPathError(404, f"Not a directory: {target.name}")
    rel = Path(rel_path)
    entries = []
    with os.scandir(target) as children:
        for child in children:
            if child.name.startswith("."):
                continue
            path = (rel / child.name).as_posix()
            try:
                if child.is_dir():
                    entries.append(WorkdirEntry(child.name, path, "dir", None))
                elif child.is_file():
                    entries.append(
                        WorkdirEntry(child.name, path, "file", _entry_size(root, child))
                    )
            except OSError:
                # A live run can remove an entry between the scandir and the stat.
                continue
    entries.sort(key=lambda entry: (entry.kind != "dir", entry.name.lower()))
    return entries


def resolve_workdir_file(project: Project, rel_path: str) -> Path:
    """Resolve a key to an existing file inside the workdir."""
    return _resolve_visible(project_dir(project), rel_path, must_exist=True)


def write_workdir_file(
    db: Session,
    project: Project,
    rel_path: str,
    chunks: Iterable[bytes],
    max_bytes: int,
) -> WorkdirEntry:
    """Stream chunks to a key inside the workdir, creating parent dirs.

    Needs the checkout to exist, since a write into an empty project dir would
    leave `workflow.clone_workflow` with a non-empty target it refuses to
    clone into. A key that already exists as a real or pseudo symlink is
    unlinked first, so the upload lands in a fresh file instead of writing
    through the link into the shared cache.
    """
    root = project_dir(project)
    # Key first, so an escape is refused as one whether or not a clone exists.
    _resolve_visible(root, rel_path, must_exist=False)
    if not has_workflow(project):
        raise WorkflowNotReadyError
    require_workdir_writable(db, project)
    rel = Path(rel_path)
    path = root.resolve() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    guest_stat = read_guest_stat(path)
    is_pseudo_symlink = guest_stat is not None and stat.S_ISLNK(guest_stat.mode)
    if path.is_symlink() or is_pseudo_symlink:
        path.unlink()
    try:
        size = stream_to_file_with_limit(chunks, path, max_bytes)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return WorkdirEntry(path.name, rel.as_posix(), "file", size)


class NetworkNotFoundError(NotFoundError):
    """No network record exists at the given project path."""

    def __init__(self) -> None:
        super().__init__("Network not found")


@dataclass(frozen=True)
class ScannedRecord:
    """A record directory found in the workdir, with its stamp if the app wrote one."""

    path: str
    stamp: ConversionStamp | None
    version: str


@dataclass(frozen=True)
class ScannedSource:
    """A network-suffixed file, its stat when seen and the record it converts to."""

    path: str
    size: int
    mtime_ns: int
    record: str


@dataclass(frozen=True)
class NetworkScan:
    """Every record in one workdir by path, and every candidate source by rank.

    Sources are in `_SOURCE_PRIORITY` order, then path: of several that map to
    one record path the first that is a network gets it.
    """

    records: list[ScannedRecord]
    sources: list[ScannedSource]


# A record path two sources share goes to the first suffix in this order.
_SOURCE_PRIORITY = (".nc", ".h5", ".xlsx")

NETWORK_STATE_FILE = "network-state.json"
_NETWORK_STATE_LOCK = "network-state.lock"
_STAGING_DIR = "staging"


def record_rel_for(source_rel: str) -> str:
    """The record path a source file converts to: its suffix swapped for `.record`."""
    return PurePosixPath(source_rel).with_suffix(RECORD_SUFFIX).as_posix()


def _scan_dir(
    directory: Path, prefix: str, scan: tuple[list[ScannedRecord], list[str]]
) -> None:
    records, candidates = scan
    try:
        with os.scandir(directory) as entries:
            children = list(entries)
    except OSError:
        return
    for child in children:
        if child.name.startswith("."):
            continue
        rel = f"{prefix}{child.name}"
        try:
            if child.is_dir(follow_symlinks=False):
                path = Path(child.path)
                if is_record_dir(path):
                    records.append(
                        ScannedRecord(rel, read_stamp(path), record_version(path))
                    )
                else:
                    _scan_dir(path, f"{rel}/", scan)
            elif (
                Path(child.name).suffix.lower() in SUPPORTED_SOURCE_SUFFIXES
                and child.is_file()
            ):
                candidates.append(rel)
        except OSError:
            # A live run can remove an entry between the scandir and the stat.
            continue


def scan_networks(project: Project) -> NetworkScan:
    """Walk the workdir for records and for files that could convert into one.

    Dot-prefixed names are skipped, a record directory is never entered, and a
    directory symlink is never followed. A file symlink counts only when
    `_resolve_visible` lets it through, so the scan sees nothing a listing would
    not. Sources are ranked by suffix (`.nc`, `.h5`, `.xlsx`, then path), so the
    caller can give a shared record path to the first one that is a network.
    """
    root = project_dir(project)
    records: list[ScannedRecord] = []
    candidates: list[str] = []
    if root.is_dir():
        _scan_dir(root, "", (records, candidates))
    stats: dict[str, os.stat_result] = {}
    for rel in candidates:
        try:
            stats[rel] = _resolve_visible(root, rel, must_exist=True).stat()
        except (InvalidPathError, OSError):
            continue
    ranked = sorted(
        stats,
        key=lambda rel: (_SOURCE_PRIORITY.index(Path(rel).suffix.lower()), rel),
    )
    sources = [
        ScannedSource(
            rel, stats[rel].st_size, stats[rel].st_mtime_ns, record_rel_for(rel)
        )
        for rel in ranked
    ]
    records.sort(key=lambda record: record.path)
    return NetworkScan(records, sources)


def network_record_dir(project: Project, rel: str) -> Path:
    """The record directory at project path `rel`, or `NetworkNotFoundError`."""
    try:
        path = _resolve_visible(project_dir(project), rel, must_exist=True)
    except (InvalidPathError, OSError) as exc:
        raise NetworkNotFoundError from exc
    if not path.is_dir() or not is_record_dir(path):
        raise NetworkNotFoundError
    return path


def delete_network_record(project: Project, rel: str) -> None:
    """Remove the record directory at project path `rel`, or `NetworkNotFoundError`.

    The directory is renamed aside first, so of two concurrent deletes exactly
    one wins the rename and the other reads 404 instead of failing mid-rmtree.
    """
    record = network_record_dir(project, rel)
    aside = record.with_name(f".{record.name}.deleting-{uuid.uuid4().hex}")
    try:
        record.rename(aside)
    except FileNotFoundError as exc:
        raise NetworkNotFoundError from exc
    shutil.rmtree(aside)


UPLOADS_DIR = "networks"
_STAGED_UPLOADS_DIR = "uploads"
_STAGED_UPLOAD_META = "upload.json"


@dataclass(frozen=True)
class StagedUpload:
    """An upload received and waiting for its conversion flow to finish."""

    upload_id: str
    filename: str
    flow_run_id: str | None
    staged_at: float = 0.0


# Room kept under the 255-byte name limit for `-N.record`.
_MAX_INGEST_NAME_BYTES = 200


def check_ingest_name(filename: str) -> str:
    """The base name of `filename`, or a `DomainError` when it cannot be ingested.

    Refused: a NUL, a dot-prefixed name (its record would be hidden from every
    listing), and one too long in bytes to leave room for `-N.record`.
    """
    name = PurePosixPath(filename).name
    if "\x00" in name:
        msg = "File name must not contain a NUL character"
        raise DomainError(msg, status_code=422)
    if name.startswith("."):
        msg = "File name must not start with a dot"
        raise DomainError(msg, status_code=422)
    if len(name.encode("utf-8", errors="surrogateescape")) > _MAX_INGEST_NAME_BYTES:
        msg = f"File name must be at most {_MAX_INGEST_NAME_BYTES} bytes"
        raise DomainError(msg, status_code=422)
    return name


def _source_stems(directory: Path) -> set[str]:
    """Case-folded stems of the source files in `directory`.

    Their records would share a path. Folded so a case-insensitive filesystem
    cannot keep picking a taken name.
    """
    try:
        names = os.listdir(directory)  # noqa: PTH208 - names only
    except OSError:
        return set()
    return {
        Path(n).stem.casefold()
        for n in names
        if Path(n).suffix.lower() in SUPPORTED_SOURCE_SUFFIXES
    }


def upload_record_rel(project: Project, filename: str) -> str:
    """The first free `networks/<stem>.record`, then `<stem>-2.record`, and so on.

    A name is taken by an existing path or by a source file next to it that
    converts to the same record.
    """
    stem = PurePosixPath(filename).stem
    root = project_dir(project)
    sources = _source_stems(root / UPLOADS_DIR)
    for index in itertools.count(1):
        name = stem if index == 1 else f"{stem}-{index}"
        rel = f"{UPLOADS_DIR}/{name}{RECORD_SUFFIX}"
        if name.casefold() not in sources and not os.path.lexists(root / rel):
            return rel
    raise AssertionError  # pragma: no cover - the count is unbounded


def upload_record_dest(project: Project, rel: str) -> Path:
    """Where the upload record `rel` (from `upload_record_rel`) is published."""
    return _resolve_visible(project_dir(project), rel, must_exist=False)


def upload_source_rel(record_rel: str, filename: str) -> str:
    """The source path kept beside upload record `record_rel`, in its file's suffix."""
    return (
        PurePosixPath(record_rel).with_suffix(PurePosixPath(filename).suffix).as_posix()
    )


def place_upload_source(
    project: Project, source: Path, source_rel: str, *, link: bool
) -> Path:
    """Put `source` beside its record under a hidden name, for `publish_upload_source`.

    The dot-prefixed name keeps scans from queueing a conversion before the
    record is published. `link` hardlinks, only safe for app-owned staging, else
    the file is copied. Nothing is left behind on failure.
    """
    final = _resolve_visible(project_dir(project), source_rel, must_exist=False)
    final.parent.mkdir(parents=True, exist_ok=True)
    dest = final.with_name(f".{uuid.uuid4().hex[:12]}-{final.name}")
    if link:
        try:
            os.link(source, dest)
        except OSError:
            pass
        else:
            return dest
    try:
        shutil.copy2(source, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


def publish_upload_source(
    project: Project, placed: Path, source_rel: str, record_rel: str
) -> None:
    """Move the file `place_upload_source` returned to its final name `source_rel`.

    A hardlink then unlink, so the inode and stat the record's stamp holds
    survive and a file that appeared at `source_rel` meanwhile is never
    overwritten. On any failure `placed` is removed and the record just
    published at `record_rel` is discarded, since a record without its source
    would be swept as an orphan; a name taken meanwhile is a `FileExistsError`.
    """
    final = _resolve_visible(project_dir(project), source_rel, must_exist=False)
    try:
        os.link(placed, final)
    except BaseException:
        placed.unlink(missing_ok=True)
        with contextlib.suppress(NetworkNotFoundError):
            delete_network_record(project, record_rel)
        raise
    placed.unlink(missing_ok=True)


def remove_source(project: Project, source_rel: str) -> None:
    """Delete the source file at `source_rel`, tolerating one already gone.

    A failed unlink raises: the caller must not report the source deleted.
    """
    _resolve_visible(project_dir(project), source_rel, must_exist=False).unlink(
        missing_ok=True
    )


def _staged_dir(project: Project, upload_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        raise NetworkNotFoundError
    return app_dir(project) / _STAGED_UPLOADS_DIR / upload_id


def stage_upload(project: Project, filename: str) -> tuple[str, Path]:
    """Make a staging dir for an incoming file and return its id and file path.

    The file keeps its own name, since pypsa reads by suffix. The dir sits under
    `.pypsa-app/`, which a scan never lists.
    """
    name = PurePosixPath(filename).name
    upload_id = uuid.uuid4().hex
    directory = _staged_dir(project, upload_id)
    directory.mkdir(parents=True)
    (directory / _STAGED_UPLOAD_META).write_text(
        json.dumps({"filename": name, "flow_run_id": None})
    )
    return upload_id, directory / name


def staged_upload_path(project: Project, upload_id: str) -> Path:
    """The staged file of upload `upload_id`, or `NetworkNotFoundError`."""
    directory = _staged_dir(project, upload_id)
    try:
        meta = json.loads((directory / _STAGED_UPLOAD_META).read_text())
    except (OSError, ValueError) as exc:
        raise NetworkNotFoundError from exc
    return directory / PurePosixPath(meta["filename"]).name


def _read_staged(directory: Path) -> StagedUpload | None:
    try:
        meta = json.loads((directory / _STAGED_UPLOAD_META).read_text())
        staged_at = (directory / _STAGED_UPLOAD_META).stat().st_mtime
        return StagedUpload(
            directory.name, str(meta["filename"]), meta["flow_run_id"], staged_at
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def list_staged_uploads(project: Project) -> list[StagedUpload]:
    """Every upload staged on the project, in id order (random, not age order)."""
    root = app_dir(project) / _STAGED_UPLOADS_DIR
    if not root.is_dir():
        return []
    found = (_read_staged(child) for child in sorted(root.iterdir()))
    return [upload for upload in found if upload is not None]


def set_staged_upload_flow(project: Project, upload_id: str, flow_run_id: str) -> None:
    """Record the flow run converting a staged upload, for the listing to watch."""
    directory = _staged_dir(project, upload_id)
    staged = _read_staged(directory)
    if staged is None:
        return
    try:
        (directory / _STAGED_UPLOAD_META).write_text(
            json.dumps({"filename": staged.filename, "flow_run_id": flow_run_id})
        )
    except FileNotFoundError:
        # A fast flow already converted the upload and took its staging down.
        logger.debug("Staged upload %s is already gone", upload_id)


def drop_staged_upload(project: Project, upload_id: str) -> None:
    """Remove an upload's staging, tolerating one already gone."""
    shutil.rmtree(_staged_dir(project, upload_id), ignore_errors=True)


def conversion_staging_root(project: Project) -> Path:
    """Where a conversion builds its record before publishing it. Pure path math."""
    return app_dir(project) / _STAGING_DIR


def record_dest(project: Project, source_rel: str) -> Path:
    """Where the record for source `source_rel` is published. Pure path math."""
    return _resolve_visible(
        project_dir(project), record_rel_for(source_rel), must_exist=False
    )


def record_matches(project: Project, source: ScannedSource) -> bool:
    """Whether the source's record was converted from the source's current stat."""
    stamp = read_stamp(record_dest(project, source.path))
    return (
        stamp is not None
        and stamp.source_size == source.size
        and stamp.source_mtime_ns == source.mtime_ns
    )


def discard_record(project: Project, source_rel: str) -> None:
    """Remove the record converted from `source_rel`, if there is one."""
    shutil.rmtree(record_dest(project, source_rel), ignore_errors=True)


def discard_orphan_record(project: Project, record_rel: str) -> None:
    """Remove the record at `record_rel` as a delete does; one already gone is fine.

    The source is looked at again first: one that has reappeared since the scan
    (an upload renamed into place after its record) keeps its record. A removal
    that fails is logged and skipped, so a listing never fails on a sweep.
    """
    try:
        stamp = read_stamp(network_record_dir(project, record_rel))
        if (
            stamp is not None
            and stamp.source_path
            and os.path.lexists(project_dir(project) / stamp.source_path)
        ):
            return
        delete_network_record(project, record_rel)
    except NetworkNotFoundError:
        return
    except OSError:
        logger.warning(
            "Orphan record could not be removed",
            extra={"project_id": str(project.id), "record_path": record_rel},
            exc_info=True,
        )


def exclude_records(project: Project) -> None:
    """Keep converted records out of the checkout's git status, once it is one.

    Keyed on `is_checkout`, not on a `.git` dir: writing `info/exclude` into the
    empty `.git` a VM mountpoint leaves would make the pre-clone workdir look
    non-empty to `dir_holds_only_app_dir` and wedge the clone. The clone writes
    the exclude itself.
    """
    root = project_dir(project)
    if is_checkout(root):
        exclude_app_dir(root, best_effort=True)


class SourceVerdict(BaseModel):
    """Why a source file is not listed as converting, valid for one stat of it.

    `not_network` is a header check that refused the file; `failed` is a
    conversion that raised, with the client-facing `detail`, `transient` when
    it may pass on a retry.
    """

    size: int
    mtime_ns: int
    kind: Literal["failed", "not_network"]
    detail: str | None = None
    # A transient failure lists as converting and is queued again from
    # `retry_at` (epoch seconds), `attempts` conversions in.
    transient: bool = False
    attempts: int = 1
    retry_at: float | None = None
    # The origin a retry restores, since a failed conversion discards the
    # stamped record that carried it.
    origin: Literal["converted", "upload"] = "converted"


def _network_state_path(project: Project) -> Path:
    return app_dir(project) / NETWORK_STATE_FILE


def read_network_state(project: Project) -> dict[str, SourceVerdict]:
    """The per-source verdicts, `{}` when there is no state file.

    A file that does not parse or validate is logged and read as empty, so the
    sources are judged again instead of the listing failing for good.
    """
    try:
        raw = json.loads(_network_state_path(project).read_text())
        verdicts = TypeAdapter(dict[str, SourceVerdict]).validate_python(raw)
    except FileNotFoundError:
        return {}
    except ValueError:
        logger.warning(
            "Network state is malformed",
            extra={"project_id": str(project.id)},
            exc_info=True,
        )
        return {}
    return verdicts


def _rewrite_network_state(
    project: Project, update: Callable[[dict[str, SourceVerdict]], None]
) -> None:
    """Apply `update` to the verdicts under the state lock and replace the file.

    Serialised across processes by an `flock` on a sibling lock file, and the
    state replaced atomically, so concurrent writers lose nothing and a reader
    never sees half a file.
    """
    directory = ensure_app_dir(project)
    with (directory / _NETWORK_STATE_LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_network_state(project)
        update(state)
        scratch = directory / f"{NETWORK_STATE_FILE}.{uuid.uuid4().hex}.tmp"
        scratch.write_text(
            json.dumps({key: value.model_dump() for key, value in state.items()})
        )
        scratch.replace(directory / NETWORK_STATE_FILE)


def set_source_verdict(
    project: Project,
    rel: str,
    verdict: SourceVerdict | None,
    *,
    only_if: Callable[[SourceVerdict | None], bool] | None = None,
) -> None:
    """Record, or with `None` clear, the verdict on source `rel`.

    With `only_if`, the write is skipped unless it holds for the verdict stored
    at the time the state lock is taken.
    """
    if only_if is None and verdict is None and rel not in read_network_state(project):
        return

    def update(state: dict[str, SourceVerdict]) -> None:
        if only_if is not None and not only_if(state.get(rel)):
            return
        if verdict is None:
            state.pop(rel, None)
        else:
            state[rel] = verdict

    _rewrite_network_state(project, update)


def prune_network_state(project: Project, keep: set[str]) -> None:
    """Drop every verdict whose source path is not in `keep`."""
    if not any(rel not in keep for rel in read_network_state(project)):
        return

    def update(state: dict[str, SourceVerdict]) -> None:
        for rel in [rel for rel in state if rel not in keep]:
            del state[rel]

    _rewrite_network_state(project, update)
