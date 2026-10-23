"""A project's Project report, its chart ledgers and boards, and its planned
run (lkslab/pypsa-app#495, #496).

Mounted under ``/projects``. A board belongs to a scope named by `kind` and
`id` (a network by its record path, a run by its id, a planned run by its
session id); like the network routes, the id travels as a query parameter,
since a record path holds slashes.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.schemas.boards import (
    BoardEntry,
    BoardScope,
    BoardSentResponse,
    LedgerRow,
    PlannedRun,
    ScopeKind,
    SeenRequest,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.report import ReportResponse
from pypsa_app.backend.services.agent.figures.log import record_outcome
from pypsa_app.backend.services.agent.planned_run import (
    planned_run,
    queue_missing_inputs,
    scope_ledger,
)
from pypsa_app.backend.services.charts.board import (
    board_response,
    get_entry,
    list_board,
    remove_entry,
)
from pypsa_app.backend.services.reports.board_send import send_to_report
from pypsa_app.backend.services.reports.project_report import (
    project_report_response,
)

router = APIRouter()

Kind = Annotated[
    ScopeKind,
    Query(description="What the board belongs to: network, run or planned"),
]
ScopeId = Annotated[
    str,
    Query(
        min_length=1,
        max_length=1024,
        description="The network's record path, the run id or the session id",
    ),
]
EntryId = Annotated[UUID, Path(description="Board entry UUID")]


@router.get("/{project_id}/report")
def get_project_report(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ReportResponse:
    """The project's Project report, made on the first call."""
    return project_report_response(db, auth.model, auth.access)


@router.get("/{project_id}/ledger")
def get_ledger(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
    kind: Kind,
    id: ScopeId,  # noqa: A002 - the scope's id, as the client names it
) -> list[LedgerRow]:
    """Every plot the scope can show, drawable or why not. An input plot
    whose dataset the store lacks queues its fetch."""
    rows = scope_ledger(db, auth.model, BoardScope(kind=kind, id=id))
    queue_missing_inputs(db, rows)
    return rows


@router.get("/{project_id}/board")
def get_board(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
    kind: Kind,
    id: ScopeId,  # noqa: A002 - the scope's id, as the client names it
) -> list[BoardEntry]:
    """The scope's board, top first."""
    scope = BoardScope(kind=kind, id=id)
    return [board_response(e) for e in list_board(db, auth.model, scope)]


@router.get("/{project_id}/planned-run")
def get_planned_run(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> PlannedRun | None:
    """The run the project's open study is planning, before it is submitted;
    null when no study is open or its run is out."""
    return planned_run(db, auth.model)


@router.post("/{project_id}/boards/{entry_id}/report")
def send_board_entry_to_report(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    entry_id: EntryId,
) -> BoardSentResponse:
    """Append the entry's chart to the Project report, once."""
    return send_to_report(db, auth.model, get_entry(db, auth.model, entry_id))


@router.delete("/{project_id}/boards/{entry_id}")
def delete_board_entry(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    entry_id: EntryId,
) -> MessageResponse:
    """Take the entry off its board."""
    remove_entry(db, get_entry(db, auth.model, entry_id))
    return MessageResponse(message="Removed from the board")


@router.post("/{project_id}/boards/{entry_id}/seen")
def note_board_entry_seen(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
    entry_id: EntryId,
    body: SeenRequest,
) -> MessageResponse:
    """Note what the viewer did with a chart the ranker put up; a chart no
    recent decision fired is noted as nothing."""
    noted = record_outcome(db, auth.model.id, entry_id, body.kind)
    return MessageResponse(message="noted" if noted else "not a ranked chart")
