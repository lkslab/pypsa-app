"""The generic recipe: any statistics query as a bar, stacked bar, line or area."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast

from agent_contract.statistics import MAX_NETWORKS, StatisticsParams
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.compilers.lines import lines
from pypsa_app.backend.services.charts.encoding import TIME_COLUMNS, assign_encoding
from pypsa_app.backend.services.charts.spec import (
    ChartRenderError,
    ChartSpec,
    Encoding,
)
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import (
    StatisticsFrame,
    StatisticsQuery,
)
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pandas as pd
    from pydantic import BaseModel

NO_TIME_AXIS = 'needs a time axis: set groupby_time="none" or a step'

Kind = Literal["bar", "stacked_bar", "line", "area"]


class StatisticsChartParams(StatisticsParams):
    """The flat statistics query plus how to draw it."""

    kind: Kind


def compute_encoded(
    params: StatisticsParams,
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    exclude: set[str],
    require_time: bool = False,
) -> tuple[StatisticsFrame, pd.DataFrame, Encoding, list[str]]:
    """Run the statistics query `params` names and encode its frame.

    `require_time` refuses a frame with no time column before encoding.
    """
    query = StatisticsQuery(
        networks=list(network_ids),
        **params.model_dump(exclude=exclude, exclude_unset=True),
    )
    result = compute_statistics(query, records)
    if len(result.frame) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(result.frame), MAX_ROWS)
    if require_time and not set(TIME_COLUMNS) & set(result.frame.columns):
        raise ChartRenderError(NO_TIME_AXIS)
    frame, enc, notes = assign_encoding(result, query)
    return result, frame, enc, notes


class StatisticsRecipe:
    """Statistics query, encoded by `assign_encoding`, drawn by one compiler."""

    name = "statistics"
    description = (
        "Any statistic as a bar, stacked_bar, line or area chart. Dimensions "
        "map to axes by one rule: time (or the first groupby column) on x, "
        "the next dimension as series; more than two is refused."
    )
    params_model = StatisticsChartParams
    max_networks = MAX_NETWORKS
    lint = True

    def render(
        self,
        params: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartSpec:
        """Compute the statistic, encode its frame and compile it."""
        params = cast("StatisticsChartParams", params)  # render_recipe validated it
        result, frame, enc, notes = compute_encoded(
            params, records, network_ids, exclude={"kind"}
        )
        if params.kind in ("bar", "stacked_bar"):
            drawn = bars(frame, enc, result.unit, stacked=params.kind == "stacked_bar")
        else:
            drawn = lines(frame, enc, result.unit, area=params.kind == "area")
        used = {
            str(v)
            for dim in (enc.x, enc.series)
            if dim == "carrier"
            for v in frame[dim].unique()
        }
        return ChartSpec(
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            unit=result.unit,
            carriers=carrier_styles(records, used),
            notes=notes,
            encoding=enc,
        )


RECIPE = StatisticsRecipe()
