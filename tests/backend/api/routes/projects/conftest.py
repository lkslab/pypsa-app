"""Fixtures shared by the project route tests."""

import pytest
from fastapi import APIRouter

from pypsa_app.backend.api.routes.project_networks import (
    router as project_networks_router,
)
from pypsa_app.backend.api.routes.projects import local_router as projects_local_router
from pypsa_app.backend.api.routes.projects import router as projects_router


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    # Local router first, matching main._include_routers, so /browse isn't
    # swallowed by GET /{project_id}.
    return (
        (projects_local_router, "/projects"),
        (projects_router, "/projects"),
        (project_networks_router, "/projects"),
    )
