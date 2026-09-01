"""Adopting a directory on this machine as a project.

Local mode's way in: the user points the app at a workflow checkout they already
have and the app takes it as-is. Nothing is copied, nothing is cloned, and no
git state is ever moved -- the only marks left inside are the app's own
`.pypsa-app/` and one line in `.git/info/exclude` that keeps it out of the tree.

The directory carries its own identity in `.pypsa-app/project.json`, so a
checkout that was registered before and has since moved reattaches to the same
project instead of forking a second one.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, User, Visibility
from pypsa_app.backend.services import workdir_git
from pypsa_app.backend.services.project_workdir import ensure_app_dir
from pypsa_app.backend.utils.validation import is_http_git_url
from pypsa_app.constants import APP_DIR_NAME

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# The exclude line, directory-anchored so it never matches a file.
_EXCLUDE_LINE = f"{APP_DIR_NAME}/"


class RegistrationError(Exception):
    """A directory was refused. Carries the status the API should answer with.

    Not an HTTPException: the same service runs from the CLI and from a
    background flow, where an HTTPException would degrade into an opaque
    "unexpected error" instead of saying what was wrong.
    """

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def register_project_dir(db: Session, path: Path, user: User) -> Project:
    """Adopt an existing checkout at ``path`` as a project owned by ``user``.

    Reattaches when the directory already carries a live project identity,
    otherwise creates the row and stamps the directory. The workflow url is read
    off `origin` for display only, so any scheme (or no remote at all) is fine.
    """
    _validate_checkout(path)

    project = _reattach(db, path)
    if project is None:
        project = Project(
            user_id=user.id,
            name=path.name,
            path=str(path),
            workflow_url=workdir_git.origin_url(path),
            workflow_sha=workdir_git.head_sha_at(path),
            visibility=Visibility.PRIVATE,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        _write_identity(project)

    _exclude_app_dir(path)
    logger.info(
        "Registered project directory",
        extra={"project_id": str(project.id), "path": str(path)},
    )
    return project


def clone_and_register(
    path: str, workflow_url: str, ref: str | None, user_id: str
) -> str:
    """Clone ``workflow_url`` into ``path`` and register it, returning its id.

    The flow body behind the clone-and-register task. Runs in a worker with its
    own DB session, and refuses a target that holds anything, so a mistyped path
    can never land a clone on top of the user's files.
    """
    target = Path(path)
    _validate_clone_target(target)
    if not is_http_git_url(workflow_url):
        msg = "workflow must be an http(s) git URL"
        raise RegistrationError(422, msg)

    try:
        workdir_git.clone_repo(workflow_url, target, ref)
    except workdir_git.GitReadError as exc:
        raise RegistrationError(422, f"clone failed: {exc}") from exc

    with new_session() as db:
        user = db.get(User, uuid.UUID(user_id))
        if user is None:
            msg = f"user {user_id} not found"
            raise RegistrationError(404, msg)
        return str(register_project_dir(db, target, user).id)


def _validate_checkout(path: Path) -> None:
    """Refuse anything that is not an existing git checkout at an absolute path."""
    if not path.is_absolute():
        msg = "path must be absolute"
        raise RegistrationError(422, msg)
    if not path.is_dir():
        msg = f"directory not found: {path}"
        raise RegistrationError(404, msg)
    if not (path / ".git").is_dir():
        msg = f"not a git repository: {path}"
        raise RegistrationError(422, msg)


def _validate_clone_target(target: Path) -> None:
    """Refuse a clone target that is not an absolute, empty-or-absent directory."""
    if not target.is_absolute():
        msg = "path must be absolute"
        raise RegistrationError(422, msg)
    if not target.exists():
        return
    if not target.is_dir():
        msg = f"target exists and is not a directory: {target}"
        raise RegistrationError(422, msg)
    if any(target.iterdir()):
        msg = f"target directory is not empty: {target}"
        raise RegistrationError(422, msg)


def _reattach(db: Session, path: Path) -> Project | None:
    """The project this directory already belongs to, repointed at ``path``.

    None when the directory carries no identity, an unreadable one, or one
    naming a project that no longer exists -- all of which mean "register it
    fresh" rather than "fail".
    """
    project_id = _stored_project_id(path)
    if project_id is None:
        return None
    project = db.get(Project, project_id)
    if project is None:
        return None
    project.path = str(path)
    db.commit()
    db.refresh(project)
    return project


def _stored_project_id(path: Path) -> uuid.UUID | None:
    """The project id the directory claims, if it claims a well-formed one."""
    identity = path / APP_DIR_NAME / "project.json"
    try:
        stored = json.loads(identity.read_text())["project_id"]
        return uuid.UUID(str(stored))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_identity(project: Project) -> None:
    """Stamp the directory with the project it belongs to, overwriting a stale id."""
    identity = ensure_app_dir(project) / "project.json"
    identity.write_text(json.dumps({"project_id": str(project.id)}))


def _exclude_app_dir(path: Path) -> None:
    """Keep `.pypsa-app/` out of the user's git status. Idempotent.

    `.git/info/exclude` rather than `.gitignore`, because the ignore file is the
    user's tracked content and this is the app's business alone.
    """
    info = path / ".git" / "info"
    exclude = info / "exclude"
    try:
        current = exclude.read_text() if exclude.exists() else ""
        if _EXCLUDE_LINE in [line.strip() for line in current.splitlines()]:
            return
        info.mkdir(parents=True, exist_ok=True)
        separator = "" if current == "" or current.endswith("\n") else "\n"
        with exclude.open("a") as handle:
            handle.write(f"{separator}{_EXCLUDE_LINE}\n")
    except OSError:
        # A read-only .git costs the user a dirty status line, not a failed
        # registration.
        logger.warning("Could not write %s", exclude)
