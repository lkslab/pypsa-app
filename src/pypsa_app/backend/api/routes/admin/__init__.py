"""Admin routes (users, projects, runs, backends, cache).

Combines per-resource sub-routers into a single `router` that
`main.py` mounts under `/api/v1/admin`.
"""

from fastapi import APIRouter

from pypsa_app.backend.api.routes.admin import (
    backends,
    cache,
    feedback,
    projects,
    runs,
    sessions,
    usage,
    users,
)

router = APIRouter()
router.include_router(users.router)
router.include_router(usage.router)
router.include_router(projects.router)
router.include_router(runs.router)
router.include_router(sessions.router)
router.include_router(backends.router)
router.include_router(feedback.router)
router.include_router(cache.router, prefix="/cache")

__all__ = ["router"]
