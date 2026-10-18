"""Agent routes (chat sessions and the back-channel).

Combines sub-routers into a single `router` that `main.py` mounts under
`/api/v1/agent`.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.agent import backchannel, sessions

router = APIRouter()
router.include_router(sessions.router)
router.include_router(backchannel.router)

__all__ = ["router"]
