"""A project's Project report, its networks' chart ledgers and Results boards
(lkslab/pypsa-app#495).

Mounted under ``/projects``. Like the network routes, a record path travels
as a query parameter, since paths hold slashes.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.schemas.boards import (
    BoardEntry,
    BoardSentResponse,
    LedgerRow,
    SeenRequest,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.report import ReportResponse
from pypsa_app.backend.services.agent.figures.log import record_outcome
from pypsa_app.backend.services.charts.board import (
    board_response,
    get_entry,
    list_board,
    remove_entry,
)
from pypsa_app.backend.services.charts.ledger import ledger_for_path
from pypsa_app.backend.services.reports.board_send import send_to_report
from pypsa_app.backend.services.reports.project_report import (
    project_report_response,
)

router = APIRouter()

NetworkPath = Annotated[
    str, Query(description="The network record's path inside the project's workdir")
]
EntryId = Annotated[UUID, Path(description="Board entry UUID")]


@router.get("/{project_id}/report")
def get_project_report(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ReportResponse:
    """The project's Project report, made on the first call."""
    return project_report_response(db, auth.model, auth.access)


@router.get("/{project_id}/networks/ledger")
def get_network_ledger(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: NetworkPath,
) -> list[LedgerRow]:
    """Every catalogue plot over the network at `path`, drawable or why not."""
    return ledger_for_path(auth.model, path)


@router.get("/{project_id}/networks/board")
def get_network_board(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
    path: NetworkPath,
) -> list[BoardEntry]:
    """The network's Results board, top first."""
    return [board_response(e) for e in list_board(db, auth.model, path)]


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
