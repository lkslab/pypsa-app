"""Reports: their default content, and the network associations behind them.

Server-side rather than in the frontend, so every client — and every future one —
opens the same document, and so a report created by the API is complete.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING
from uuid import uuid4

from pypsa_app.backend.models import Report, report_networks
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.report import (
    ChartBlock,
    KpiBlock,
    ReportContent,
    ReportResponse,
    Section,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.utils.allowlists import StatisticName


def report_response(report: Report, access: Access) -> ReportResponse:
    """A report's response, stamped with the access it was resolved under.

    ``access.role`` is only ``None`` before a caller has cleared a report
    dependency at all, which never happens here: every call site first
    resolved (or itself is) the access that let it reach this report.
    """
    role = access.role
    if role is None:  # pragma: no cover - defensive, see docstring above
        msg = "report_response called without a resolved role"
        raise AssertionError(msg)
    return ReportResponse(
        id=report.id,
        name=report.name,
        owner=UserPublicResponse.model_validate(report.owner),
        network_ids=report.network_ids,
        content=ReportContent.model_validate(report.content),
        project_id=report.project_id,
        effective_role=role,
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def _bar(statistic: StatisticName, title: str) -> ChartBlock:
    return ChartBlock(
        type="chart",
        id=uuid4().hex[:8],
        title=title,
        statistic=statistic,
        viz="bar",
        parameters={"groupby": ["carrier"], "nice_names": True},
        width=0.5,
    )


def default_report_content() -> ReportContent:
    """Capacity, then dispatch, then costs, the order the story is told in."""
    return ReportContent(
        sections=[
            Section(
                id=uuid4().hex[:8],
                title="Headlines",
                blocks=[
                    KpiBlock(
                        type="kpi",
                        id=uuid4().hex[:8],
                        title="Optimal Capacity",
                        statistic="optimal_capacity",
                        unit="MW",
                        width=0.33,
                    ),
                    KpiBlock(
                        type="kpi",
                        id=uuid4().hex[:8],
                        title="System Cost",
                        statistic="system_cost",
                        unit="EUR",
                        width=0.33,
                    ),
                    KpiBlock(
                        type="kpi",
                        id=uuid4().hex[:8],
                        title="Curtailment",
                        statistic="curtailment",
                        unit="MWh",
                        width=0.33,
                    ),
                ],
            ),
            Section(
                id=uuid4().hex[:8],
                title="Capacity",
                blocks=[
                    _bar("optimal_capacity", "Optimal capacity by carrier"),
                    _bar("installed_capacity", "Installed capacity by carrier"),
                ],
            ),
            Section(
                id=uuid4().hex[:8],
                title="Dispatch",
                blocks=[
                    ChartBlock(
                        type="chart",
                        id=uuid4().hex[:8],
                        title="Energy balance over time",
                        statistic="energy_balance",
                        viz="area",
                        parameters={
                            "groupby": ["carrier"],
                            "aggregate_time": False,
                            "nice_names": True,
                        },
                        width=1.0,
                    )
                ],
            ),
            Section(
                id=uuid4().hex[:8],
                title="Costs",
                blocks=[
                    _bar("capex", "Capital expenditure by carrier"),
                    _bar("opex", "Operational expenditure by carrier"),
                ],
            ),
        ],
    )


def set_report_networks(
    db: Session, report: Report, network_ids: list[uuid.UUID]
) -> None:
    """Replace a report's association rows, keeping the caller's order as position.

    A plain secondary relationship cannot fill ``position``, so the rows are
    written by hand.
    """
    db.execute(report_networks.delete().where(report_networks.c.report_id == report.id))
    if network_ids:
        db.execute(
            report_networks.insert(),
            [
                {"report_id": report.id, "network_id": nid, "position": i}
                for i, nid in enumerate(network_ids)
            ],
        )
