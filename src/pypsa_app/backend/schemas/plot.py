from pydantic import Field

from pypsa_app.backend.schemas.statistics import StatisticsParams
from pypsa_app.backend.utils.allowlists import VizType


class PlotParams(StatisticsParams):
    """Request schema for plot generation (extends StatisticsParams with plot_type)"""

    plot_type: VizType = Field(
        ..., description="Plot method (e.g., 'bar', 'area', 'line')"
    )
