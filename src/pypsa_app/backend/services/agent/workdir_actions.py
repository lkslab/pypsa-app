"""What a turn's workdir, network and session-file tools read, as services.

Each was a back-channel route before the agent ran in-process; the bodies
moved here unchanged, so the shapes the tools hand the model stay the same.
Reads ask only for the turn's viewer access, the session-file write opens
with the editor requirement.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.schemas.artifacts import SessionFileContent, SessionFileWritten
from pypsa_app.backend.schemas.statistics import (
    AgentStatisticsRequest,
    AgentStatisticsResponse,
)
from pypsa_app.backend.services.agent.landing import project_networks
from pypsa_app.backend.services.agent.network_data import agent_network_statistics
from pypsa_app.backend.services.agent.results import (
    AgentNetworkListed,
    AgentNetworkQuery,
    AgentNetworkQueryResponse,
    AgentNetworkStatisticsRequest,
    AgentNetworkStatisticsResponse,
    AgentWorkflowConfigsResponse,
)
from pypsa_app.backend.services.agent.session_files import (
    read_session_file,
    write_session_file,
)
from pypsa_app.backend.services.agent.workflow_configs import (
    project_workflow_configs,
)
from pypsa_app.backend.services.networks.sql import query_record
from pypsa_app.backend.services.networks.store import require_network
from pypsa_app.backend.services.statistics.service import (
    statistics_query,
    statistics_table,
)

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.policy import Access

# The rows of a statistics table the agent's tool shows the model; it keeps no
# more than this, so the rest are not serialized.
AGENT_ROWS = 200


def workflow_configs(access: Access) -> AgentWorkflowConfigsResponse:
    """The project's own config files, read off the clone, to pick one to run."""
    return AgentWorkflowConfigsResponse(
        configs=project_workflow_configs(access.project)
    )


def list_networks(access: Access) -> list[AgentNetworkListed]:
    """The project's ready networks, the summary the landing block carries."""
    return [
        AgentNetworkListed.model_validate(info)
        for info in project_networks(access.project)
    ]


def query_network(access: Access, path: str, sql: str) -> AgentNetworkQueryResponse:
    """A read-only SQL query against a network's record.

    404, same message either way, when the path is no network record in the
    project.
    """
    body = AgentNetworkQuery(path=path, sql=sql)
    record_dir = require_network(access.project, body.path)
    return AgentNetworkQueryResponse(**query_record(record_dir, body.sql))


def network_statistics(
    access: Access, paths: list[str], specs: list[dict[str, Any]]
) -> AgentNetworkStatisticsResponse:
    """pypsa statistics over the project's networks, per spec key."""
    body = AgentNetworkStatisticsRequest.model_validate(
        {"paths": paths, "specs": specs}
    )
    results = agent_network_statistics(
        access.project, body.paths, [spec.model_dump() for spec in body.specs]
    )
    return AgentNetworkStatisticsResponse(results=results)


def project_statistics(
    access: Access, networks: list[str], query: dict[str, Any]
) -> AgentStatisticsResponse:
    """The first `AGENT_ROWS` rows of a statistic over the project's networks.

    404, same message either way, when a path is no network record there.
    """
    body = AgentStatisticsRequest.model_validate({"networks": networks, "query": query})
    resolved = statistics_query(body.networks, body.query)
    records = [require_network(access.project, path) for path in resolved.networks]
    table = statistics_table(resolved, records)
    total = len(next(iter(table.columns.values()), []))
    return AgentStatisticsResponse(
        metric=table.metric,
        unit=table.unit,
        dimensions=table.dimensions,
        columns={name: cells[:AGENT_ROWS] for name, cells in table.columns.items()},
        total_rows=total,
    )


def read_file(access: Access, session_id: uuid.UUID, path: str) -> SessionFileContent:
    """One session file, session-relative."""
    content = read_session_file(access.project, session_id, path)
    return SessionFileContent(path=path, content=content)


def write_file(
    access: Access, session_id: uuid.UUID, path: str, content: str
) -> SessionFileWritten:
    """Write one session file, whole; a bundle `data` change names it as its source."""
    require(access, ProjectRole.EDITOR)
    written = write_session_file(access.project, session_id, path, content)
    return SessionFileWritten(path=path, bytes_written=written)
