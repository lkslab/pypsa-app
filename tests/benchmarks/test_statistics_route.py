"""`POST /statistics` end to end: request validation, record lookup, compute, JSON.

The k networks are one record hardlinked under k distinct paths (a request may
list each path once), which is optimistic on the page cache: a real comparison
reads k different files. A timed call is two requests, a capacity table and a
daily energy balance, so both a static and a time-indexed metric are covered.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.statistics import router as statistics_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from pypsa_app.backend.services.statistics.service import statistics_table
from tests.helpers.bench import check_budget, measure
from tests.helpers.users import add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fastapi import FastAPI

pytestmark = pytest.mark.benchmark

_SCALES = ("scale", "small")
_REPEAT = {"scale": 5, "small": 20}
_KS = (1, 8)

CASE_IDS: tuple[str, ...] = tuple(
    f"route.statistics.{k}.{scale}" for scale in _SCALES for k in _KS
)

_CAPACITY: dict[str, Any] = {"metric": "installed_capacity", "groupby": ["carrier"]}
_BALANCE: dict[str, Any] = {
    "metric": "energy_balance",
    "filters": {"bus_carrier": "AC"},
    "step": "D",
}


def _link_tree(src: Path, dest: Path) -> None:
    """`dest` as a hardlinked copy of `src`, a byte copy across devices."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(src, dest, copy_function=os.link)
    except OSError:
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(src, dest, copy_function=shutil.copy2)


class _Setup:
    """A client, a project and the paths of `k` linked copies of one record."""

    def __init__(self, app: FastAPI, record: Path, k: int) -> None:
        app.state.rate_limiter = None
        with new_session() as db:
            user = add_user(db)
            project = add_project(db, user)
            authenticate_as(app, user)
            self.project_id = str(project.id)
            workdir = project_dir(project)
        self.paths = [f"networks/bench-{i}.record" for i in range(k)]
        self.records = [workdir / p for p in self.paths]
        for dest in self.records:
            _link_tree(record, dest)
        self.client = TestClient(app)

    def body(self, spec: dict[str, Any]) -> dict[str, Any]:
        return {**spec, "project_id": self.project_id, "networks": self.paths}

    def post(self, spec: dict[str, Any]) -> Any:
        res = self.client.post("/statistics", json=self.body(spec))
        assert res.status_code == 200, res.text
        return res


@pytest.fixture
def app(app_factory: Callable[..., FastAPI]) -> FastAPI:
    return app_factory((statistics_router, "/statistics"))


def test_route_matches_the_service(app: FastAPI, small_record_path: Path) -> None:
    """Guards the timed path against being an error path or a different query."""
    setup = _Setup(app, small_record_path, 1)
    for spec in (_CAPACITY, _BALANCE):
        body = setup.post(spec).json()
        query = StatisticsQuery(**spec, networks=setup.paths)
        table = statistics_table(query, setup.records)
        assert body["columns"] == table.columns
        assert body["metric"] == table.metric
        assert len(body["columns"]["value"]) > 0


def test_case_ids_are_the_cross_product() -> None:
    assert len(set(CASE_IDS)) == len(CASE_IDS) == len(_SCALES) * len(_KS)


@pytest.mark.parametrize("scale", _SCALES)
@pytest.mark.parametrize("k", _KS)
def test_statistics_route(
    k: int, scale: str, app: FastAPI, request: pytest.FixtureRequest
) -> None:
    record = request.getfixturevalue(f"{scale}_record_path")
    setup = _Setup(app, record, k)

    def call() -> None:
        setup.post(_CAPACITY)
        setup.post(_BALANCE)

    check_budget(measure(f"route.statistics.{k}.{scale}", call, repeat=_REPEAT[scale]))
