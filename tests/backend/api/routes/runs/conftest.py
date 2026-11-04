"""Fixtures shared by the run route tests."""

import pytest
from fastapi import FastAPI

from pypsa_app.backend.api.routes.runs import router as runs_router


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))
