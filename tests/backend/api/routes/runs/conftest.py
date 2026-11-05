"""Fixtures shared by the run route tests."""

import pytest
from fastapi import APIRouter

from pypsa_app.backend.api.routes.runs import router as runs_router


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)
