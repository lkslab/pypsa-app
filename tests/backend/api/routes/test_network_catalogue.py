"""GET .../networks/catalogue: a record's profile and the charts it can draw."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.api.routes.project_networks import router as networks_router
from tests.support.networks import add_project_record, example_network, solved
from tests.support.users import admin_user

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"), (charts_router, ""))


def test_the_catalogue_profiles_the_record_and_every_definition_renders(
    app: FastAPI, db: Session
) -> None:
    record = add_project_record(
        db, admin_user(db), solved(example_network("ac_dc_meshed"))
    )
    client = TestClient(app)

    res = record.get(client, "catalogue")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["profile"]["electricity"] == "AC"
    drawable = [e for e in body["entries"] if e["definition"] is not None]
    assert drawable
    for entry in drawable:
        rendered = client.post(
            "/charts/render",
            json={
                "project_id": str(record.project_id),
                "definition": entry["definition"],
            },
        )
        assert rendered.status_code == 200, (entry["slug"], rendered.text)


def test_an_unknown_path_is_a_404(app: FastAPI, db: Session) -> None:
    record = add_project_record(
        db, admin_user(db), solved(example_network("ac_dc_meshed"))
    )

    res = TestClient(app).get(record.url("catalogue"), params={"path": "nope.record"})

    assert res.status_code == 404
