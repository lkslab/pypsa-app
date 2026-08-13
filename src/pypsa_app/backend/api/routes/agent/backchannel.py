"""Endpoints the agent service calls with a turn token.

The token embeds the turn's user, so these routes authorize as that user
without a session cookie or API key.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.models import Network, Report, User
from pypsa_app.backend.schemas.agent import (
    AgentReportCreate,
    AgentReportCreatedResponse,
)
from pypsa_app.backend.services.agent_report import markdown_to_report_content
from pypsa_app.backend.utils.agent_token import verify_turn_token

logger = logging.getLogger(__name__)

router = APIRouter()


def get_turn_user(
    authorization: Annotated[str, Header()],
    db: Session = Depends(get_db),
) -> User:
    """Resolve the Bearer turn token to its user. 401 on anything invalid."""
    token = authorization.removeprefix("Bearer ").strip()
    data = verify_turn_token(token)
    if data is None:
        raise HTTPException(401, "Invalid turn token")
    user = db.get(User, data.user_id)
    if user is None:
        raise HTTPException(401, "Invalid turn token")
    return user


@router.post("/reports", response_model=AgentReportCreatedResponse, status_code=201)
def create_agent_report(
    body: AgentReportCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_turn_user),
) -> AgentReportCreatedResponse:
    """Save agent markdown as a regular report owned by the turn's user."""
    content = markdown_to_report_content(body.markdown)
    report = Report(
        user_id=user.id, name=body.name, content=content.model_dump(mode="json")
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)


@router.get("/networks")
def list_agent_networks(
    db: Session = Depends(get_db),
    user: User = Depends(get_turn_user),
) -> list[dict[str, str]]:
    """Minimal network listing for the agent. Owner scoped for now."""
    networks = db.scalars(select(Network).where(Network.user_id == user.id)).all()
    return [{"id": str(n.id), "name": n.name or ""} for n in networks]
