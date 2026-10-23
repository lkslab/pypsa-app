"""The chart ledger: catalogue plots over a project's ready networks, by row id."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.models import User
from pypsa_app.backend.services.charts.catalogue import PLOTS, UNSOLVED
from pypsa_app.backend.services.charts.ledger import (
    LedgerRowNotFoundError,
    network_ledger,
    project_ledger,
    resolve_row,
    row_id,
    split_row_id,
)
from pypsa_app.backend.services.networks.store import scan_project_networks
from tests.helpers.networks import (
    add_record_network,
    dispatch_network,
    solved,
    stamp_record,
)
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def app(app_factory):  # type: ignore[no-untyped-def]
    return app_factory()


@pytest.fixture
def project(app, db: Session) -> Project:  # type: ignore[no-untyped-def]
    system = db.scalar(select(User).where(User.username == "system"))
    assert system is not None
    return add_project(db, system)


def _entries(project: Project):
    return {e.path: e for e in scan_project_networks(project, live=False).entries}


def test_row_ids_round_trip_a_path_holding_the_separator() -> None:
    value = row_id("runs/a#b/net.record", "02-annual-energy-flows")
    assert split_row_id(value) == ("runs/a#b/net.record", "02-annual-energy-flows")


@pytest.mark.parametrize("bad", ["", "no-separator", "#slug", "path#"])
def test_a_malformed_row_id_is_not_found(bad: str) -> None:
    with pytest.raises(LedgerRowNotFoundError):
        split_row_id(bad)


def test_an_unsolved_record_lists_every_plot_with_its_reason(project: Project) -> None:
    rel = add_record_network(project, "networks/raw.record", dispatch_network())
    stamp_record(project, rel, name="raw")
    rows = network_ledger(project, _entries(project)[rel])

    assert [r.plot.slug for r in rows] == [p.slug for p in PLOTS]
    assert all(r.row_id == f"{rel}#{r.plot.slug}" for r in rows)
    assert all(r.network.name == "raw" and not r.network.solved for r in rows)
    by_slug = {r.plot.slug: r for r in rows}
    sankey = by_slug["02-annual-energy-flows"]
    assert not sankey.available
    assert sankey.reason == UNSOLVED
    assert sankey.definition is None
    assert all(r.plot.role.endswith(".") for r in rows)
    assert all(r.record_version for r in rows)


def test_a_solved_record_offers_definitions(project: Project) -> None:
    rel = add_record_network(project, "networks/opt.record", solved(dispatch_network()))
    stamp_record(project, rel, name="opt")
    rows = {r.plot.slug: r for r in network_ledger(project, _entries(project)[rel])}

    sankey = rows["02-annual-energy-flows"]
    assert sankey.available
    assert sankey.reason is None
    assert sankey.definition is not None
    assert sankey.definition.networks == [rel]
    assert rows["08-fuel-prices"].available is False


def test_the_project_ledger_covers_ready_records_only(project: Project) -> None:
    first = add_record_network(project, "networks/one.record", dispatch_network())
    second = add_record_network(project, "networks/two.record", dispatch_network())
    rows = project_ledger(project)

    assert {r.network.path for r in rows} == {first, second}
    assert len(rows) == 2 * len(PLOTS)


def test_resolve_row_finds_a_plot_and_refuses_the_rest(project: Project) -> None:
    rel = add_record_network(project, "networks/one.record", dispatch_network())
    row = resolve_row(project, f"{rel}#06-cost-treemap")
    assert row.plot.number == 6
    assert row.network.path == rel

    with pytest.raises(LedgerRowNotFoundError):
        resolve_row(project, f"{rel}#99-no-such-plot")
    with pytest.raises(LedgerRowNotFoundError):
        resolve_row(project, "networks/missing.record#06-cost-treemap")
