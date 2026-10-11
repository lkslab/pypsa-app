"""The landing state a session's turn starts from: its networks and specs.

Both ways into the main agent (Bob, `agents/bob.md`) end here: a study whose passed
run's networks were promoted, or a project the user brought a network to.
`landing_state` is what `services.agent.turn_spec` puts on the turn payload and
what the Context tab mirrors, and `project_networks` is also what the agent's
`GET /agent/networks` lists, so the model and the observer read one summary.
`solved` is read off the record's output frames per call (pypsa's own
`objective` never survives the record round trip), a directory open per
network. `new_since_reply` marks a network added after the session's last
completed reply, so the main agent can notice an import mid-conversation;
nothing is new on a first turn, and the agent's own `GET /agent/networks`
(no session) never sets it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from sqlalchemy import func, select

from pypsa_app.backend.kernel.record_views import has_results
from pypsa_app.backend.models import AgentMessage, MessageStatus, Network
from pypsa_app.backend.services.agent.artifacts import SPECS, peek_session_artifact

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


class SnapshotInfo(TypedDict):
    count: int
    start: str | None
    end: str | None
    freq: str | None


class ProjectNetworkInfo(TypedDict):
    id: str
    name: str
    solved: bool
    source_run_id: str | None
    snapshots: SnapshotInfo | None
    bus_carriers: list[str]
    countries: list[str]
    created_at: str | None
    record_missing: bool
    # The record's host path, None once it has gone from disk; the sandbox
    # mounts it read-only for figure scripts.
    record_path: str | None
    # Added after the session's last completed reply (see the module doc).
    new_since_reply: bool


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


def network_info(
    network: Network, *, since: datetime | None = None
) -> ProjectNetworkInfo:
    """One network's summary, the row's metadata plus the record's solved flag.

    `since` is the session's last reply time; a network created after it is
    marked new. None (no session, or none replied yet) marks nothing.
    """
    missing = network.record_missing
    added = network.created_at
    return ProjectNetworkInfo(
        id=str(network.id),
        name=network.name or "",
        solved=not missing and has_results(Path(network.record_path)),
        source_run_id=str(network.source_run_id) if network.source_run_id else None,
        snapshots=_snapshots(network.dimensions),
        bus_carriers=_facet_names(network.facets, "carriers"),
        countries=_facet_names(network.facets, "countries"),
        created_at=network.created_at.isoformat() if network.created_at else None,
        record_missing=missing,
        record_path=None if missing else str(network.record_path),
        new_since_reply=since is not None and added is not None and added > since,
    )


def project_networks(
    db: Session, project: Project, *, since: datetime | None = None
) -> list[ProjectNetworkInfo]:
    """Every network of `project`, oldest first, those after `since` marked new."""
    rows = db.scalars(
        select(Network)
        .where(Network.project_id == project.id)
        .order_by(Network.created_at, Network.id)
    ).all()
    return [network_info(row, since=since) for row in rows]


def last_reply_at(db: Session, session_id: uuid.UUID) -> datetime | None:
    """When the session's latest completed assistant reply ended, None before
    any did. The turn's own streaming row is excluded by status; a row that
    never streamed (created complete) counts from its creation."""
    ended = func.coalesce(AgentMessage.completed_at, AgentMessage.created_at)
    return db.scalar(
        select(ended)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.role == "assistant",
            AgentMessage.status != MessageStatus.STREAMING,
        )
        .order_by(ended.desc())
        .limit(1)
    )


def landing_state(db: Session, project: Project, session_id: uuid.UUID) -> LandingState:
    """The project's networks and the session's specs text, as a turn starts."""
    return LandingState(
        networks=project_networks(db, project, since=last_reply_at(db, session_id)),
        specs=peek_session_artifact(project, session_id, SPECS),
    )
