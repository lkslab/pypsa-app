"""Agent routes (chat sessions and the service back-channel).

Combines sub-routers into a single `router` that `main.py` mounts under
`/api/v1/agent` when the agent is configured.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.agent import backchannel, gallery, sessions, turns

router = APIRouter()
router.include_router(sessions.router)
router.include_router(turns.router)
router.include_router(gallery.router)
router.include_router(backchannel.router)

__all__ = ["router"]
