"""The report a network gets before anyone has edited one.

Server-side rather than in the frontend, so every client — and every future one —
opens the same document, and so a report created by the API is complete.
"""

from uuid import uuid4

from pypsa_app.backend.schemas.report import (
    ChartBlock,
    KpiBlock,
    ReportContent,
    Section,
)
from pypsa_app.backend.utils.allowlists import StatisticName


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
