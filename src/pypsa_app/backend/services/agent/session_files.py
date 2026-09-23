"""Session files: what a session's agents author for the workflow to read.

A bundle's `data` change replaces a model input wholesale with a file the
Runner wrote, named under `source` relative to the session's `files/` dir
(`project_workdir.session_files_dir`). The overlay copies it onto the
change's `target` when the submission is applied. Plain text only, capped
by `agent_session_file_max_bytes`; the path rules are
`project_workdir.session_file_path`'s.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, NamedTuple

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.projects.workdir import (
    session_file_path,
    session_files_dir,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import Project


class SessionFileError(DomainError):
    """Client-facing: names the session-relative path, never a filesystem path."""

    status_code = 422


class SessionFileEntry(NamedTuple):
    path: str
    size: int


def write_session_file(
    project: Project, session_id: uuid.UUID, rel_path: str, content: str
) -> int:
    """Write a session file, creating its parent dirs; returns the byte count."""
    data = content.encode()
    if len(data) > settings.agent_session_file_max_bytes:
        msg = (
            f"'{rel_path}' is {len(data)} bytes, over the "
            f"{settings.agent_session_file_max_bytes}-byte cap for a session file"
        )
        raise SessionFileError(msg)
    target = session_file_path(project, session_id, rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return len(data)


def read_session_file(project: Project, session_id: uuid.UUID, rel_path: str) -> str:
    """A session file's text; a missing one is an error naming the path."""
    target = session_file_path(project, session_id, rel_path)
    if not target.is_file():
        msg = f"no session file '{rel_path}'"
        raise SessionFileError(msg)
    return target.read_text(errors="replace")


def list_session_files(
    project: Project, session_id: uuid.UUID
) -> list[SessionFileEntry]:
    """Every session file, session-relative, sorted by path."""
    root = session_files_dir(project, session_id)
    if not root.is_dir():
        return []
    entries: list[SessionFileEntry] = []
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            path = os.path.join(dirpath, name)  # noqa: PTH118 os.walk pairs with os.path
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            entries.append(SessionFileEntry(rel, os.path.getsize(path)))  # noqa: PTH202
    return sorted(entries)


__all__ = [
    "SessionFileEntry",
    "SessionFileError",
    "list_session_files",
    "read_session_file",
    "write_session_file",
]
