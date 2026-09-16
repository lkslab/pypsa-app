"""Agent session files: the sources of a bundle's `data` changes."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.schemas.artifacts import (
    SessionFileContent,
    SessionFileEntry,
    SessionFileList,
    SessionFileWrite,
    SessionFileWritten,
)
from pypsa_app.backend.services.agent.session_files import (
    list_session_files,
    read_session_file,
    write_session_file,
)

router = APIRouter()


@router.get("/files")
def list_agent_files(
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> SessionFileList:
    """Every file the session has written, session-relative."""
    entries = list_session_files(context.project, context.turn.session.id)
    return SessionFileList(
        files=[SessionFileEntry(path=e.path, size=e.size) for e in entries]
    )


@router.get("/files/{path:path}")
def get_agent_file(
    path: str,
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> SessionFileContent:
    """Read one session file."""
    content = read_session_file(context.project, context.turn.session.id, path)
    return SessionFileContent(path=path, content=content)


@router.put("/files/{path:path}")
def put_agent_file(
    path: str,
    body: SessionFileWrite,
    context: Annotated[TurnContext, Depends(require_editor)],
) -> SessionFileWritten:
    """Write one session file, whole; a bundle `data` change names it as its source."""
    written = write_session_file(
        context.project, context.turn.session.id, path, body.content
    )
    return SessionFileWritten(path=path, bytes_written=written)
