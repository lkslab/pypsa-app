"""Figures a turn drops into chat.

A tool call uploads bytes over the back-channel into the session's app-owned
figures dir and gets an opaque id back; a session-scoped route later serves
the file to the browser.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError, UnsupportedSourceError
from pypsa_app.backend.services.network_import import stream_to_file_with_limit
from pypsa_app.backend.services.project_workdir import ensure_session_dir, session_dir

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pypsa_app.backend.models import Project

FIGURE_MEDIA: dict[str, str] = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".html": "text/html",
}

# Two shapes: an uploaded file's opaque hex id, or a rendered card's
# "<index>-<slug>/figure.<ext>" pair (figure_id and interactive_id alike).
_FIGURE_ID_RE = re.compile(
    r"(?:[0-9a-f]{32}\.(?:png|svg|html)|\d+-[a-z0-9_-]+/figure\.(?:png|html))"
)

_INDEX_DIR_RE = re.compile(r"^(\d+)-")


class FigureError(DomainError):
    """A figure could not be stored or resolved. Client-facing."""

    status_code = 422


def store_figure(
    project: Project,
    session_id: uuid.UUID,
    filename: str,
    chunks: Iterable[bytes],
    max_bytes: int,
) -> str:
    """Write an uploaded figure under the session dir, returning its figure_id.

    The extension comes from the uploaded filename, lowercased before the
    `FIGURE_MEDIA` lookup. A stream that runs past `max_bytes` leaves no
    partial file behind.
    """
    suffix = Path(filename).suffix.lower()
    if suffix not in FIGURE_MEDIA:
        msg = "unsupported figure type"
        raise UnsupportedSourceError(msg)
    figures_dir = ensure_session_dir(project, session_id) / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    figure_id = f"{uuid.uuid4().hex}{suffix}"
    dest = figures_dir / figure_id
    try:
        stream_to_file_with_limit(chunks, dest, max_bytes)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return figure_id


def figure_path(project: Project, session_id: uuid.UUID, figure_id: str) -> Path:
    """The path a `figure_id` names, validated but not checked for existence."""
    if not _FIGURE_ID_RE.fullmatch(figure_id):
        msg = "Figure not found"
        raise FigureError(msg, status_code=404)
    return session_dir(project, session_id) / "figures" / figure_id


def next_figure_index(project: Project, session_id: uuid.UUID) -> int:
    """The next free `<k>-` prefix for a rendered card's output dir.

    1 when the session has no rendered figures yet, else the highest existing
    index plus one, gaps included: an index is never reused.
    """
    figures_dir = session_dir(project, session_id) / "figures"
    if not figures_dir.is_dir():
        return 1
    indices = [
        int(match.group(1))
        for child in figures_dir.iterdir()
        if child.is_dir() and (match := _INDEX_DIR_RE.match(child.name))
    ]
    return max(indices, default=0) + 1
