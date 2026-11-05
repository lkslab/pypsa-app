"""The ranker's database reader (`services/agent/figures/context.py`): the
pure pieces."""

from __future__ import annotations

import uuid
from datetime import datetime

from pypsa_app.backend.schemas.boards import (
    LedgerNetwork,
    LedgerPlot,
    LedgerRow,
    LedgerScope,
)
from pypsa_app.backend.services.agent.figures.context import newest_run_first


def _row(path: str, slug: str, run_id: uuid.UUID | None) -> LedgerRow:
    return LedgerRow(
        row_id=f"{path}#{slug}",
        scope=LedgerScope(kind="network", id=path, name=path),
        network=LedgerNetwork(
            path=path, name=path, run_id=run_id, origin="workflow", solved=True
        ),
        plot=LedgerPlot(slug=slug, number=int(slug[:2]), name=slug, role="results"),
        available=True,
        version="v1",
    )


def test_the_newest_runs_networks_come_first_and_runless_ones_last() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    rows = [
        _row("results/runs/1/a.record", "02-annual-energy-flows", first),
        _row("results/runs/1/a.record", "05-energy-balance-horizon", first),
        _row("results/runs/2/b.record", "02-annual-energy-flows", second),
        _row("results/runs/2/b.record", "05-energy-balance-horizon", second),
        _row("results/upload.record", "02-annual-energy-flows", None),
    ]
    created = {
        first: datetime(2026, 11, 4, 15, 41),  # noqa: DTZ001 naive TIMESTAMP
        second: datetime(2026, 11, 4, 16, 39),  # noqa: DTZ001
    }

    ordered = newest_run_first(rows, created)

    assert [r.row_id for r in ordered] == [
        "results/runs/2/b.record#02-annual-energy-flows",
        "results/runs/2/b.record#05-energy-balance-horizon",
        "results/runs/1/a.record#02-annual-energy-flows",
        "results/runs/1/a.record#05-energy-balance-horizon",
        "results/upload.record#02-annual-energy-flows",
    ]
    # a run the table no longer holds ranks as no run
    assert [r.scope.id for r in newest_run_first(rows, {})][
        -1
    ] == "results/upload.record"
