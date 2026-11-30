"""Request and response of the session fork route."""

from uuid import UUID

from pydantic import BaseModel

from pypsa_app.backend.schemas.agent import AgentSessionView
from pypsa_app.backend.schemas.project import ProjectResponse


class AgentSessionForkCreate(BaseModel):
    message_id: UUID


class AgentSessionForkResponse(BaseModel):
    """The branch, its project, and the queued reply when the fork opened one."""

    session: AgentSessionView
    project: ProjectResponse
    message_id: UUID | None = None
