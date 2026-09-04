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

_FIGURE_ID_RE = re.compile(r"[0-9a-f]{32}\.(png|svg|html)")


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
        raise ValueError(msg)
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
        msg = "malformed figure id"
        raise ValueError(msg)
    return session_dir(project, session_id) / "figures" / figure_id
