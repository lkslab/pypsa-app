"""Project workdir store, the one module that owns workdir paths.

The workdir is the workflow git checkout itself, with repo content at the root
and app-owned state under a git-excluded `.pypsa-app/` inside it. A provisioned
project's workdir sits under `projects_path/{id}`. A registered one *is* the
directory the user handed us, carried on `Project.path`. Callers hand in a
project plus a workdir-relative key and get resolution, listing, writes, and
promotion of run outputs into Network rows. Nothing else in pypsa-app may touch
workdir paths.
"""

from __future__ import annotations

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

from pypsa_app.backend.errors import DomainError, ErrorCode, UnsupportedSourceError
from pypsa_app.backend.kernel.layout import (
    LAYOUT_FILE,
    WorkflowLayout,
    WorkflowLayoutError,
    parse_layout,
)
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.networks.guest_stat import (
    guest_symlink_target,
    read_guest_stat,
)
from pypsa_app.backend.services.networks.importer import (
    check_source_suffix,
    import_network_file,
)
from pypsa_app.backend.services.networks.uploads import (
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError, validate_path
from runner.control import APP_DIR

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Network, Project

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


def dir_holds_only_app_dir(path: Path) -> bool:
    """True when `path` is absent or holds nothing but the app-owned dir.

    A provisioned project's `.pypsa-app/` container exists before its first
    clone, and an empty `.git` is a VM mountpoint (`is_checkout`) that `git
    init` fills in place, so both count as empty for cloning purposes.
    """
    if not path.is_dir():
        return True
    return all(
        child.name == APP_DIR or (child.name == ".git" and _is_empty_dir(child))
        for child in path.iterdir()
    )


# The exclude lines. `.pypsa-app/` is directory-anchored so it never matches a
# file. `.script-*` hides the script runner's temp script/input/output files
# (`runner.percall.script_run.run_script`/`stream_script`), which live directly
# in the workdir rather than under `.pypsa-app/` since the VM mounts them by
# real path.
_EXCLUDE_LINES = (f"{APP_DIR}/", ".script-*")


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
    (`GET /outputs`, `start_run`'s carry-over) or blocking boot healing. Same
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
    contents are validated on write instead (`services/figure_bundles.py`).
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


def promote_network(
    db: Session, project: Project, rel_path: str, run: Run | None = None
) -> Network:
    """Promote a workdir network file into a Network row owned by the project.

    Copies the source into a temp path and imports that copy, so the source
    file is never touched. Every promotion is its own network, including a
    second promotion of the same output. The display name comes from the request
    key, not `source.name`: a cache hit resolves to an opaque blob name with
    neither the caller's suffix nor a meaningful filename.
    """
    require_workdir_writable(db, project)
    source = resolve_workdir_file(project, rel_path)
    display_name = PurePosixPath(rel_path).name
    try:
        suffix = check_source_suffix(display_name)
    except UnsupportedSourceError as exc:
        msg = f"{exc}, got: {rel_path}"
        raise UnsupportedSourceError(msg) from exc
    tmp = make_temp_path(project.id, suffix)
    shutil.copy(source, tmp)
    try:
        return import_network_file(
            tmp,
            original_filename=display_name,
            path_key=project.id,
            db=db,
            source_run_id=run.id if run else None,
            source_path=rel_path,
            project_id=project.id,
            dest_dir=ensure_app_dir(project) / "networks",
        )
    finally:
        tmp.unlink(missing_ok=True)
