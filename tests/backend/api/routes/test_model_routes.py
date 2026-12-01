"""`GET /models` and `GET /models/{id}`: the registry listing."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.models import router as models_router
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_user, authenticate_as


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((models_router, "/models"),)


@pytest.fixture(autouse=True)
def _fixture_registry() -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")


def test_listing_carries_the_default_and_every_model(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/models/")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["default_model"] == "alpha"
    alpha = next(m for m in body["models"] if m["id"] == "alpha")
    assert alpha["cards"] >= 1
    assert {"display_name", "status", "pinned_ref", "scorecards", "sectors"} <= set(
        alpha
    )


def test_one_model_by_id(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/models/alpha")

    assert res.status_code == 200, res.text
    assert res.json()["id"] == "alpha"


def test_unknown_id_is_a_404_listing_the_registry(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/models/nonsense")

    assert res.status_code == 404
    assert "alpha" in res.text
