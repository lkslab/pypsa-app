"""Agent baseline run lookup and creation."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    session_project,
)
from pypsa_app.backend.referee.bundle import ModelName
from pypsa_app.backend.schemas.agent import (
    AgentBaselineRequest,
    AgentBaselineResponse,
    AgentBaselineVariants,
)
from pypsa_app.backend.services.agent.baseline import (
    BaselineError,
    baseline_state,
    ensure_baseline,
    find_baseline,
)
from pypsa_app.backend.services.agent.baseline_profile import (
    ProfileError,
    list_variants,
)
from pypsa_app.backend.services.project_workdir import WorkspaceNotReadyError
from pypsa_app.backend.services.run_dispatch import get_user_backends
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/baseline/variants")
def get_agent_baseline_variants(
    _context: Annotated[TurnContext, Depends(get_turn_context)],
    model: ModelName = "pypsa-eur",
) -> AgentBaselineVariants:
    """The model's config variant names, default variant first.

    A pure knowledge-base lookup, unscoped to the session's project. Still
    turn-token gated, like every other back-channel route.
    """
    try:
        variants = list_variants(settings.knowledge_path, model)
    except ProfileError as exc:
        raise HTTPException(422, str(exc)) from exc
    return AgentBaselineVariants(model=model, variants=variants)


@router.get("/baseline")
def get_agent_baseline(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    model: ModelName = "pypsa-eur",
    variant: str = "config.yaml",
) -> AgentBaselineResponse:
    """The session project's baseline run for ``variant``, or 404 without one."""
    project = session_project(db, context)
    run = find_baseline(db, project, variant)
    if run is None:
        raise HTTPException(404, "No baseline run for this variant")
    try:
        state = baseline_state(project, run, model=model)
    except (BaselineError, ProfileError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            409, "Baseline overlay is missing from the workdir"
        ) from exc
    return AgentBaselineResponse(
        run_id=state.run_id,
        name=state.variant,
        status=state.status,
        variant=state.variant,
        solved_path=state.solved_path,
        ready=state.ready,
        created=False,
    )


@router.post("/baseline")
async def create_agent_baseline(
    body: AgentBaselineRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBaselineResponse:
    """Find or dispatch the session project's baseline run.

    Backend selection mirrors `create_agent_run`: the caller picks one only
    when more than one is available, `ensure_baseline` then refuses anything
    but the local backend.
    """
    user = context.user
    session = context.turn.session
    project = session_project(db, context)

    available = get_user_backends(user, db)
    if not available:
        raise HTTPException(503, "No execution backends available")
    if body.backend_id is not None:
        backend = next((b for b in available if b.id == body.backend_id), None)
        if backend is None:
            raise HTTPException(403, "You don't have access to the requested backend")
    elif len(available) == 1:
        backend = available[0]
    else:
        raise HTTPException(
            400, "backend_id is required when multiple backends are available"
        )

    try:
        run, created = await ensure_baseline(
            db,
            user=user,
            session=session,
            project=project,
            backend=backend,
            model=body.model,
            variant=body.variant,
        )
        state = baseline_state(project, run, model=body.model)
    except (BaselineError, ProfileError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            409, "Baseline overlay is missing from the workdir"
        ) from exc

    logger.info(
        "Agent baseline %s",
        "created" if created else "reused",
        extra={"run_id": str(run.id), "created_by": user.username},
    )
    return AgentBaselineResponse(
        run_id=state.run_id,
        name=state.variant,
        status=state.status,
        variant=state.variant,
        solved_path=state.solved_path,
        ready=state.ready,
        created=created,
    )
