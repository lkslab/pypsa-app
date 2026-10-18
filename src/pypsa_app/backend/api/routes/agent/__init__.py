"""Agent routes (chat sessions).

Combines sub-routers into a single `router` that `main.py` mounts under
`/api/v1/agent`.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.agent import sessions

router = APIRouter()
router.include_router(sessions.router)

__all__ = ["router"]
