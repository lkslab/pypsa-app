"""Two views of the generic statistics: the duration curve and the heatmap."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from agent_contract.statistics import MAX_NETWORKS, StatisticsParams
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.duration import duration
from pypsa_app.backend.services.charts.compilers.heatmap import heatmap
from pypsa_app.backend.services.charts.recipes.statistics import compute_encoded
from pypsa_app.backend.services.charts.spec import ChartRenderError, ChartSpec
from pypsa_app.backend.services.statistics.query import STATIC_METRICS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    import pandas as pd
    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.compilers.axes import Drawn
    from pypsa_app.backend.services.charts.spec import Encoding

NO_TIME_AXIS = 'needs a time axis: set groupby_time="none" or a step'


class _TimeView:
    """A view over a statistic that keeps a time column."""

    name: str
    description: str
    params_model = StatisticsParams
    max_networks = MAX_NETWORKS
    lint = True
    _draw: Callable[[pd.DataFrame, Encoding, str | None], Drawn]

    def render(
        self,
        params: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartSpec:
        """Compute the statistic and draw it, refusing a frame with no time."""
        params = cast("StatisticsParams", params)
        if params.metric in STATIC_METRICS:
            msg = (
                f"{params.metric} has no time axis; "
                "chart a time-resolved metric instead"
            )
            raise ChartRenderError(msg)
        result, frame, enc, notes = compute_encoded(
            params, records, network_ids, exclude=set(), time_refusal=NO_TIME_AXIS
        )
        if not enc.time:
            raise ChartRenderError(NO_TIME_AXIS)
        drawn = self._draw(frame, enc, result.unit)
        used = (
            {str(v) for v in frame["carrier"].unique()}
            if enc.series == "carrier"
            else set()
        )
        return ChartSpec(
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            unit=result.unit,
            carriers=carrier_styles(records, used),
            notes=notes,
            encoding=enc,
        )


class DurationCurveRecipe(_TimeView):
    """Each series sorted descending over the share of snapshots."""

    name = "duration_curve"
    description = (
        "Duration curve of a time-resolved statistic: each series sorted "
        "descending over the share of snapshots (0-100 %). Needs "
        'groupby_time="none" or a step.'
    )
    _draw = staticmethod(duration)


class HeatmapRecipe(_TimeView):
    """Time on x, one row per series value, colour by value."""

    name = "heatmap"
    description = (
        "Heatmap of a time-resolved statistic: time on x, one row per series "
        'value, colour by value. Needs groupby_time="none" or a step.'
    )
    _draw = staticmethod(heatmap)


DURATION_CURVE = DurationCurveRecipe()
HEATMAP = HeatmapRecipe()
