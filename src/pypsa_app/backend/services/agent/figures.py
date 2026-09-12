"""Figures a turn drops into chat.

A tool call uploads bytes over the back-channel into the session's app-owned
figures dir and gets an opaque id back; a session-scoped route later serves
the file to the browser. A `.json` upload is a chart artifact (the ECharts
`figure.json` contract), validated before it ever touches disk. The other
media types are opaque static files.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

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

# A chart spec's own cap, independent of the network-upload limit
# (max_upload_size_mb defaults to 2000 MB, sized for streamed network files).
# A figure.json is buffered in memory and json.loads'ed, which can expand
# several-fold, so it gets a small cap of its own. 8 MiB comfortably covers
# the spec's 200k-cell dataset cap (a few MB of JSON) with headroom.
FIGURE_JSON_MAX_BYTES = 8 * 1024 * 1024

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
    for an oversized upload, and `validate_figure`'s own length check turns that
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
    """Validate then write atomically, so a rejected upload never lands on disk.

    The temp name carries a random suffix so two concurrent replaces of the
    same figure never share (and corrupt) one temp file. `finally` unlinks it
    whether the write or the rename is what failed, so a crash never leaves a
    stale `.tmp` behind.
    """
    try:
        validate_figure(data, max_bytes=max_bytes)
    except FigureSpecError as exc:
        # The client-facing detail is the findings list, not FigureSpecError's
        # own short summary, so a retrying tool sees every violation at once.
        exc.detail = render_findings(exc.findings)
        raise
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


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
    partial file behind. A `.json` upload is buffered in memory (bounded by
    the lesser of `max_bytes` and `FIGURE_JSON_MAX_BYTES`, its own cap
    independent of the network-upload limit) and passed through
    `validate_figure` before anything is written. A `FigureSpecError`
    propagates with its findings as the detail.

    `replace` names an existing `.json` figure of this session to overwrite
    in place, keeping its id. Anything else (unknown id, wrong session, a
    non-`.json` id) is a 404, the same refusal as a lookup of an unknown
    figure. A `replace` also requires the upload itself to be `.json`,
    rejected up front rather than as a confusing validation failure.
    """
    suffix = Path(filename).suffix.lower()
    if suffix not in FIGURE_MEDIA:
        msg = "unsupported figure type"
        raise UnsupportedSourceError(msg)
    if replace is not None and suffix != ".json":
        msg = "replace requires a .json upload"
        raise FigureError(msg)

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
        json_max_bytes = min(max_bytes, FIGURE_JSON_MAX_BYTES)
        data = _read_bounded(chunks, json_max_bytes)
        _write_json_figure(dest, data, json_max_bytes)
    else:
        try:
            stream_to_file_with_limit(chunks, dest, max_bytes)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    return figure_id


def list_session_figures(db: Session, session_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every figure the session's turns attached, oldest first, one entry per id.

    Read from the stored message parts (the `figure` chips a turn's events
    folded in), so a re-attach under the same id shows once, with its latest
    name and caption. What the report writer picks its embeds from.
    """
    rows = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.created_at.asc())
    ).all()
    figures: dict[str, dict[str, Any]] = {}
    for row in rows:
        parts = row.parts.get("parts", []) if isinstance(row.parts, dict) else []
        for part in parts:
            if not isinstance(part, dict) or part.get("type") != "figure":
                continue
            figure_id = str(part.get("figure_id") or "")
            if not figure_id:
                continue
            figures.pop(figure_id, None)
            figures[figure_id] = {
                "figure_id": figure_id,
                "name": str(part.get("name") or ""),
                "caption": str(part.get("caption") or ""),
                "media_type": str(part.get("media_type") or ""),
            }
    return list(figures.values())


def figure_path(project: Project, session_id: uuid.UUID, figure_id: str) -> Path:
    """The path a `figure_id` names, validated but not checked for existence."""
    if not _FIGURE_ID_RE.fullmatch(figure_id):
        msg = "Figure not found"
        raise FigureError(msg, status_code=404)
    return session_dir(project, session_id) / "figures" / figure_id


def _render_failure_text(figure_id: str, error: str) -> str:
    return (
        f"Figure {figure_id} failed to render in the browser: {error}. "
        "Re-attach a corrected figure.json with the same figure_id."
    )


def _is_same_render_failure(message: AgentMessage, text: str) -> bool:
    """Whether `message` already reports this exact render failure.

    Compared in full (figure_id and error both), not just the figure_id
    prefix. A changed error after a re-attach (the model's fix didn't work,
    or failed differently) must still reach the model as a new event.
    """
    parts = message.parts.get("parts", []) if isinstance(message.parts, dict) else []
    if not parts:
        return False
    return bool(parts[0].get("text") == text)


def record_render_failure(
    db: Session, session: AgentSession, figure_id: str, error: str
) -> None:
    """Post one event row so the next turn's history carries the render failure.

    Mirrors the resume flow's synthetic turn (`services/agent/resume.py`): an
    "event"-role message the model reads as user context. This does not start
    a turn of its own -- it just gives the next one something to react to.

    404s like any other figure lookup when `figure_id` is malformed or names
    nothing in this session's figures dir. An exact repeat of the latest
    event (same figure_id *and* the same error) is a no-op, so a client that
    retries the probe cannot flood the history with duplicates -- but a
    changed error (a re-attach's fix didn't work, or failed differently)
    still gets its own event.
    """
    project = session.project
    if project is None:
        msg = "Figure not found"
        raise FigureError(msg, status_code=404)
    path = figure_path(project, session.id, figure_id)
    if not path.is_file():
        msg = "Figure not found"
        raise FigureError(msg, status_code=404)

    text = _render_failure_text(figure_id, error)
    latest_event = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session.id, AgentMessage.role == "event")
        .order_by(AgentMessage.created_at.desc())
        .limit(1)
    ).first()
    if latest_event is not None and _is_same_render_failure(latest_event, text):
        return

    message = AgentMessage(
        session_id=session.id,
        role="event",
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
    )
    db.add(message)
    session.updated_at = utcnow()
    db.commit()
