"""The project root, the app-owned dir and the files the app keeps under it."""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.errors import ConflictError, ErrorCode
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.record import (
    RECORD_SUFFIX,
    SUPPORTED_SOURCE_SUFFIXES,
    is_record_dir,
)
from runner.contentstore import DirectoryStore, Store
from runner.control import APP_DIR
from runner.sitetier import SNAKEMAKE_CACHE_DIRNAME, tier_root

if TYPE_CHECKING:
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
    """The local-mode pixi directory (not created here), dot-prefixed like
    `snakemake_cache_dir`."""
    return settings.projects_path / ".pixi"


def store_dir() -> Path:
    """The content store root (not created here)."""
    return settings.store_path


def local_store() -> DirectoryStore:
    """The hub's local tier under `store_dir()`."""
    return DirectoryStore(Path(tier_root(str(store_dir()))))


def content_store() -> Store:
    """The hub's content-addressed store, tiered over the bucket when one is set."""
    local = local_store()
    shared = bucket()
    return local if shared is None else TieredStore(local, shared)


def snakemake_cache_dir() -> Path:
    """The app-wide snakemake cache root (not created here), dot-prefixed so it never
    collides with a project dir."""
    return settings.projects_path / SNAKEMAKE_CACHE_DIRNAME


def workdir_locks_dir() -> Path:
    """The dir of the per-project workdir lock files on sqlite (not created here)."""
    return settings.projects_path / ".locks"


def is_checkout(path: Path) -> bool:
    """True when `path` holds a git checkout, keyed on `.git/HEAD` since a VM leaves an
    empty `.git`."""
    return (path / ".git" / "HEAD").is_file()


def has_workflow(project: Project) -> bool:
    """True when the workflow checkout is ready to run from, a provisioned one also
    needing its sha."""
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
    """True when `path` is absent or holds nothing but the app-owned dir, an empty
    `.git` or an upload folder."""
    if not path.is_dir():
        return True
    return all(
        child.name == APP_DIR
        or (child.name == ".git" and _is_empty_dir(child))
        or (child.name == UPLOADS_DIR and _holds_only_records(child))
        for child in path.iterdir()
    )


# `.pypsa-app/` and `*.record/` are directory-anchored, and `.script-*` hides the script
# runner's temp files.
_EXCLUDE_LINES = (f"{APP_DIR}/", f"*{RECORD_SUFFIX}/", ".script-*")


def exclude_app_dir(path: Path, *, best_effort: bool = False) -> None:
    """Keep `.pypsa-app/` and the script runner's temp files out of the checkout's git
    status. Idempotent.

    Uses `.git/info/exclude` since `.gitignore` is the checkout's own, and a write
    failure is logged.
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


# Machine-local snapshot bookkeeping inside the app dir, never published.
SNAPSHOT_STATE_DIR = f"{APP_DIR}/state"


def snapshot_marker(workdir: Path) -> Path:
    """The file naming the snapshot version `workdir` was last materialised at."""
    return workdir / SNAPSHOT_STATE_DIR / "snapshot.json"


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
    """Create the app-owned dir with its identity file and return it."""
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    if not (path / _IDENTITY_NAME).exists():
        write_project_identity(project)
    return path


def sessions_dir(project: Project) -> Path:
    """The dir holding every agent session's dir. Pure path math, no I/O."""
    return app_dir(project) / "sessions"


def session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """An agent session's dir under the app-owned tree. Pure path math, no I/O."""
    return sessions_dir(project) / str(session_id)


def create_session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """Create a session's dir and return it, with no clone gate."""
    ensure_app_dir(project)
    path = session_dir(project, session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


SESSION_RUNS_DIR = "runs"


def study_run_configfile(session_id: uuid.UUID, run_id: uuid.UUID) -> str:
    """The workdir-relative path of a study run's folded config."""
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_RUNS_DIR}/{run_id}/config.yaml"


def study_run_config_file(
    project: Project, session_id: uuid.UUID, run_id: uuid.UUID
) -> Path:
    """The path a study run's folded config writes to, its dir created, gated on
    the checkout."""
    if not has_workflow(project):
        raise WorkflowNotReadyError
    sdir = create_session_dir(project, session_id)
    path = sdir / SESSION_RUNS_DIR / str(run_id)
    path.mkdir(parents=True, exist_ok=True)
    return path / "config.yaml"


SESSION_REVIEW_DIR = "review"


def study_review_configfile(session_id: uuid.UUID) -> str:
    """The workdir-relative path of the folded config a bundle review dry-runs."""
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_REVIEW_DIR}/config.yaml"


def study_review_config_file(project: Project, session_id: uuid.UUID) -> Path:
    """The path a review's folded config writes to, its dir created, gated on
    the checkout."""
    if not has_workflow(project):
        raise WorkflowNotReadyError
    sdir = create_session_dir(project, session_id)
    path = sdir / SESSION_REVIEW_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path / "config.yaml"


def delete_project_files(root: Path, *, registered: bool) -> None:
    """Remove the app's files for a deleted project, sparing a registered dir."""
    shutil.rmtree(root / APP_DIR, ignore_errors=True)
    if not registered:
        shutil.rmtree(root, ignore_errors=True)
