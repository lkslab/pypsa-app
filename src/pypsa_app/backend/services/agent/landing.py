"""The landing state a session's turn starts from: its networks and specs.

Both ways into the main agent (Bob, `agents/bob.md`) end here: a study whose
passed run's outputs converted into records, or a project the user brought a
network to. `landing_state` is what `services.agent.turn_input` puts on the turn
input and what the Context tab mirrors, and `project_networks` is also what
the agent's networks listing returns, so the model and the observer read one
summary. Networks are the project's ready records (`scan_project_networks`),
keyed by their project-relative record path; `solved` is read off the record's
output frames per call (pypsa's own `objective` never survives the record round
trip), and the axes and facets come off the record too (`record_info`), a
directory open per network. `new_since_reply` marks a record written after the
session's last completed reply, so the main agent can notice an import
mid-conversation; nothing is new on a first turn, and the agent's own
networks listing (no session) never sets it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, TypedDict

from sqlalchemy import func, select

from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.schemas.boards import BoardScope
from pypsa_app.backend.services.agent.artifacts import SPECS, peek_session_artifact
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.charts.board import board_slugs
from pypsa_app.backend.services.charts.ledger import network_ledger
from pypsa_app.backend.services.networks.info import record_info
from pypsa_app.backend.services.networks.store import scan_project_networks
from recordstats.views import has_results

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry

logger = logging.getLogger(__name__)


class SnapshotInfo(TypedDict):
    count: int
    start: str | None
    end: str | None
    freq: str | None


class ProjectNetworkInfo(TypedDict):
    # The project-relative record path, the key every network tool takes.
    path: str
    name: str
    solved: bool
    run_id: str | None
    snapshots: SnapshotInfo | None
    bus_carriers: list[str]
    countries: list[str]
    # The record's host path; the sandbox mounts it read-only for figure scripts.
    record_path: str | None
    # Added after the session's last completed reply (see the module doc).
    new_since_reply: bool
    # The catalogue plots the record can draw, by slug, and those already on
    # its Results board at the current record version (lkslab/pypsa-app#495).
    plots: list[str]
    board: list[str]


@dataclass(frozen=True)
class LandingState:
    networks: list[ProjectNetworkInfo]
    # The session's specs.yaml as written, None when nothing wrote it yet.
    specs: str | None


def _snapshots(dimensions: Any) -> SnapshotInfo | None:
    if not isinstance(dimensions, dict):
        return None
    timesteps = dimensions.get("timesteps")
    if not isinstance(timesteps, dict) or "count" not in timesteps:
        return None
    return SnapshotInfo(
        count=int(timesteps["count"]),
        start=timesteps.get("start"),
        end=timesteps.get("end"),
        freq=timesteps.get("freq"),
    )


def _facet_names(facets: Any, key: str) -> list[str]:
    if not isinstance(facets, dict):
        return []
    value = facets.get(key)
    if isinstance(value, dict):
        return sorted(str(k) for k in value)
    if isinstance(value, list):
        return sorted(str(v) for v in value)
    return []


def _written_at(record_dir: Path) -> datetime | None:
    """When the record directory was written, from its own mtime.

    Naive UTC, the convention every row timestamp (`utcnow`) follows, so the
    comparison against `last_reply_at` never mixes aware and naive.
    """
    try:
        stamp = datetime.fromtimestamp(record_dir.stat().st_mtime, tz=UTC)
    except OSError:
        return None
    return stamp.replace(tzinfo=None)


def _plots(project: Project, entry: NetworkEntry) -> list[str]:
    """The slugs of the catalogue plots the record can draw, catalogue order."""
    try:
        return [r.plot.slug for r in network_ledger(project, entry) if r.available]
    except Exception:  # noqa: BLE001 - a summary, not a refusal; the entry still lists
        logger.debug("record at %s has no ledger", entry.path)
        return []


def network_info(
    project: Project,
    entry: NetworkEntry,
    *,
    since: datetime | None = None,
    board: Sequence[str] = (),
) -> ProjectNetworkInfo:
    """One ready record's summary: its stamp's facts plus what the record holds.

    `since` is the session's last reply time; a record written after it is
    marked new. None (no session, or none replied yet) marks nothing. `board`
    is the slugs already on the record's Results board.
    """
    record_dir = workdir.resolve_workdir_file(project, entry.path)
    dimensions: dict[str, Any] | None = None
    facets: dict[str, Any] | None = None
    try:
        info = record_info(record_dir)
        dimensions = info["dimensions"]
        facets = info["facets"]
    except Exception:  # noqa: BLE001 - a summary, not a refusal; the entry still lists
        logger.debug("record at %s not summarisable", entry.path)
    written = _written_at(record_dir)
    return ProjectNetworkInfo(
        path=entry.path,
        name=entry.name,
        solved=has_results(record_dir),
        run_id=str(entry.run_id) if entry.run_id else None,
        snapshots=_snapshots(dimensions),
        bus_carriers=_facet_names(facets, "carriers"),
        countries=_facet_names(facets, "countries"),
        record_path=str(record_dir),
        new_since_reply=since is not None and written is not None and written > since,
        plots=_plots(project, entry),
        board=list(board),
    )


def project_networks(
    project: Project, *, since: datetime | None = None, db: Session | None = None
) -> list[ProjectNetworkInfo]:
    """Every ready network of `project`, by path, those after `since` marked new.

    With `db`, each carries the slugs on its Results board at its current
    version; without, `board` is empty.
    """
    listing = scan_project_networks(project, live=False)
    infos: list[ProjectNetworkInfo] = []
    for entry in listing.entries:
        if entry.state != "ready":
            continue
        on_board: set[str] = set()
        if db is not None and entry.version is not None:
            scope = BoardScope(kind="network", id=entry.path)
            on_board, _ = board_slugs(db, project, scope, entry.version)
        infos.append(network_info(project, entry, since=since, board=sorted(on_board)))
    return infos


def last_reply_at(db: Session, session_id: uuid.UUID) -> datetime | None:
    """When the session's latest completed assistant reply ended, None before
    any did. The turn's own row is excluded by status, queued or streaming
    (the input is built before the row moves to streaming); a row that never
    streamed (created complete) counts from its creation."""
    ended = func.coalesce(AgentMessage.completed_at, AgentMessage.created_at)
    return db.scalar(
        select(ended)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.role == "assistant",
            AgentMessage.status.not_in(OPEN_STATUSES),
        )
        .order_by(ended.desc())
        .limit(1)
    )


def landing_state(db: Session, project: Project, session_id: uuid.UUID) -> LandingState:
    """The project's networks and the session's specs text, as a turn starts."""
    return LandingState(
        networks=project_networks(project, since=last_reply_at(db, session_id), db=db),
        specs=peek_session_artifact(project, session_id, SPECS),
    )
