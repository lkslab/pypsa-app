"""The Findings back channel: the blocks of the session's plots-only report.

The active agent adds a block when a turn draws a significant chart, swaps
one when a nicer version supersedes it and removes one on request;
`services.agent.findings` owns the markdown and the refusals.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.models import Report
from pypsa_app.backend.schemas.findings import (
    AgentFindingsMutated,
    AgentFindingsResponse,
    FindingAction,
    FindingBlock,
    FindingBlockCreate,
    FindingBlockReplace,
)
from pypsa_app.backend.services.agent import findings
from pypsa_app.backend.services.agent.session_report import (
    FINDINGS_NAME,
    session_report,
)

router = APIRouter()


def _blocks(db: Session, context: TurnContext) -> list[FindingBlock]:
    return [
        FindingBlock(**block.model_dump())
        for block in findings.list_blocks(db, context.turn.session)
    ]


def _mutated(
    db: Session,
    context: TurnContext,
    report: Report,
    figure_id: str,
    action: FindingAction,
) -> AgentFindingsMutated:
    return AgentFindingsMutated(
        report_id=report.id,
        project_id=report.project_id,
        name=report.name,
        figure_id=figure_id,
        action=action,
        blocks=_blocks(db, context),
    )


@router.get("/findings")
def get_findings(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentFindingsResponse:
    """The blocks in Findings, in document order. Empty, with no report id,
    before the first block is added; never creates the row."""
    report = session_report(db, context.turn.session)
    return AgentFindingsResponse(
        report_id=report.id if report is not None else None,
        name=report.name if report is not None else FINDINGS_NAME,
        blocks=_blocks(db, context),
    )


@router.post("/findings/blocks", status_code=201)
def add_finding(
    body: FindingBlockCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentFindingsMutated:
    """Append a block for a figure of the project; 422 when the figure is
    already in Findings or is not a bundle of the project."""
    report = findings.add_block(
        db,
        context.turn.session,
        figure_id=body.figure_id,
        headline=body.headline,
        gist=body.gist,
        note=body.note,
    )
    return _mutated(db, context, report, body.figure_id, "added")


@router.put("/findings/blocks/{figure_id}")
def replace_finding(
    figure_id: str,
    body: FindingBlockReplace,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentFindingsMutated:
    """Rewrite one block: a new figure, new words, or both; 404 when no
    block carries `figure_id`."""
    report = findings.replace_block(
        db,
        context.turn.session,
        figure_id,
        new_figure_id=body.new_figure_id,
        headline=body.headline,
        gist=body.gist,
        note=body.note,
    )
    return _mutated(db, context, report, body.new_figure_id or figure_id, "replaced")


@router.delete("/findings/blocks/{figure_id}")
def remove_finding(
    figure_id: str,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentFindingsMutated:
    """Delete one block; 404 when no block carries `figure_id`."""
    report = findings.remove_block(db, context.turn.session, figure_id)
    return _mutated(db, context, report, figure_id, "removed")
