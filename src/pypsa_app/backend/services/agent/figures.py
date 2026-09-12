"""Figures a turn drops into chat.

A tool call uploads bytes over the back-channel into the session's app-owned
figures dir and gets an opaque id back; a session-scoped route later serves
the file to the browser. A `.json` upload is a chart artifact (the ECharts
`figure.json` contract), validated before it ever touches disk; the other
media types are opaque static files.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError, UnsupportedSourceError
from pypsa_app.backend.models import AgentMessage, utcnow
from pypsa_app.backend.services.agent.figure_spec import (
    FigureSpecError,
    render_findings,
    validate_figure,
)
from pypsa_app.backend.services.project_workdir import ensure_session_dir, session_dir
from pypsa_app.backend.services.uploads import stream_to_file_with_limit

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project

FIGURE_MEDIA: dict[str, str] = {
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".html": "text/html",
    ".json": "application/json",
}

# An uploaded file's opaque hex id, the only shape a figure_id takes now that
# rendered-card ids are gone.
_FIGURE_ID_RE = re.compile(r"[0-9a-f]{32}\.(?:png|svg|html|json)")

# What `replace` may name: only a chart artifact can be replaced in place.
_JSON_FIGURE_ID_RE = re.compile(r"[0-9a-f]{32}\.json")


class FigureError(DomainError):
    """A figure could not be stored or resolved. Client-facing."""

    status_code = 422


def _read_bounded(chunks: Iterable[bytes], max_bytes: int) -> bytes:
    """Accumulate chunks in memory, stopping once past `max_bytes`.

    Kept in memory (not written to disk first) since a `.json` upload must be
    validated before anything lands on disk. The stop-early cap bounds memory
    for an oversized upload; `validate_figure`'s own length check turns that
    into the client-facing finding.
    """
    buf = bytearray()
    cap = max_bytes + 1
    for chunk in chunks:
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > cap:
            break
    return bytes(buf)


def _write_json_figure(dest: Path, data: bytes, max_bytes: int) -> None:
    """Validate then write atomically, so a rejected upload never lands on disk."""
    try:
        validate_figure(data, max_bytes=max_bytes)
    except FigureSpecError as exc:
        # The client-facing detail is the findings list, not FigureSpecError's
        # own short summary, so a retrying tool sees every violation at once.
        exc.detail = render_findings(exc.findings)
        raise
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(dest)


def store_figure(
    project: Project,
    session_id: uuid.UUID,
    filename: str,
    chunks: Iterable[bytes],
    max_bytes: int,
    *,
    replace: str | None = None,
) -> str:
    """Write an uploaded figure under the session dir, returning its figure_id.

    The extension comes from the uploaded filename, lowercased before the
    `FIGURE_MEDIA` lookup. A stream that runs past `max_bytes` leaves no
    partial file behind. A `.json` upload is read fully (bounded by
    `max_bytes`) and passed through `validate_figure` before anything is
    written; a `FigureSpecError` propagates with its findings as the detail.

    `replace` names an existing `.json` figure of this session to overwrite
    in place, keeping its id; anything else (unknown id, wrong session, a
    non-`.json` id) is a 404, the same refusal as a lookup of an unknown
    figure.
    """
    suffix = Path(filename).suffix.lower()
    if suffix not in FIGURE_MEDIA:
        msg = "unsupported figure type"
        raise UnsupportedSourceError(msg)

    figures_dir = ensure_session_dir(project, session_id) / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)

    if replace is not None:
        if not _JSON_FIGURE_ID_RE.fullmatch(replace):
            msg = "Figure not found"
            raise FigureError(msg, status_code=404)
        dest = figures_dir / replace
        if not dest.is_file():
            msg = "Figure not found"
            raise FigureError(msg, status_code=404)
        figure_id = replace
    else:
        figure_id = f"{uuid.uuid4().hex}{suffix}"
        dest = figures_dir / figure_id

    if figure_id.endswith(".json"):
        _write_json_figure(dest, _read_bounded(chunks, max_bytes), max_bytes)
    else:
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


def record_render_failure(
    db: Session, session: AgentSession, figure_id: str, error: str
) -> None:
    """Post one event row so the next turn's history carries the render failure.

    Mirrors the resume flow's synthetic turn (`services/agent/resume.py`): an
    "event"-role message the model reads as user context. This does not start
    a turn of its own -- it just gives the next one something to react to.
    """
    text = (
        f"Figure {figure_id} failed to render in the browser: {error}. "
        "Re-attach a corrected figure.json with the same figure_id."
    )
    message = AgentMessage(
        session_id=session.id,
        role="event",
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
    )
    db.add(message)
    session.updated_at = utcnow()
    db.commit()
