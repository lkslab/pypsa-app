"""The preset table: its ids, that each template still renders, and the prose."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import CompareChart, TableData
from pypsa_app.backend.services.charts.presets import PRESETS, Preset, presets_prose
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("comparison")


# ac_dc_meshed's AC buses carry no unit, so energy_balance reports none.
UNITLESS = {"dispatch_weeks"}


SIX = [
    "capacity_mix",
    "compare_system_cost",
    "dispatch_weeks",
    "marginal_prices",
    "price_duration",
    "price_heatmap",
]

COMPARE = [
    "compare_cost_by_sector",
    "compare_emissions_change",
    "compare_capacity_expansion",
    "compare_transmission",
    "compare_energy_balance",
    "compare_curtailment",
    "compare_price_duration",
    "compare_capacity_factors",
    "compare_market_values",
    "compare_investment",
    "compare_monthly_prices",
    "compare_heat_supply",
    "compare_hydrogen_balance",
]

# Presets whose carrier the `scenarios` fixture lacks, expected to render a clean 422.
ABSENT: set[str] = set()


def test_presets_hold_the_six_then_the_thirteen_in_order() -> None:
    assert list(PRESETS) == [*SIX, *COMPARE]


def test_the_six_are_unchanged() -> None:
    assert [PRESETS[i].source for i in SIX] == [
        "statistics",
        "statistics",
        "statistics",
        "statistics",
        "statistics",
        "statistics",
    ]
    assert PRESETS["capacity_mix"].line() == (
        "source=statistics form=stacked_bar "
        'query={"metric":"optimal_capacity","groupby":["carrier"]}'
    )


@pytest.mark.parametrize("preset", [PRESETS[i] for i in SIX], ids=SIX)
def test_every_preset_renders_on_the_meshed_fixture(
    preset: Preset, stats_fixtures: FixtureStore
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    payload = render_payload(
        preset.source, dict(preset.query), f.records, f.networks, preset.form
    )

    assert isinstance(payload.data, TableData)
    assert payload.data.rows
    assert bool(payload.unit) is (preset.id not in UNITLESS)


@pytest.mark.parametrize("preset_id", ["capacity_mix", "compare_system_cost"])
def test_comparison_presets_render_on_two_networks(
    preset_id: str, stats_fixtures: FixtureStore
) -> None:
    preset = PRESETS[preset_id]
    f = stats_fixtures.get("comparison")
    payload = render_payload(
        preset.source, dict(preset.query), f.records, f.networks, preset.form
    )

    assert len(f.networks) == 2
    assert isinstance(payload.data, TableData)
    assert payload.data.rows


def test_line_is_source_form_and_compact_query() -> None:
    assert PRESETS["capacity_mix"].line() == (
        "source=statistics form=stacked_bar "
        'query={"metric":"optimal_capacity","groupby":["carrier"]}'
    )


def test_prose_has_one_line_per_preset_naming_its_id() -> None:
    lines = presets_prose().split("\n")

    assert len(lines) == len(PRESETS)
    for line, (preset_id, preset) in zip(lines, PRESETS.items(), strict=True):
        assert line == f"- {preset_id}: {preset.purpose}. {preset.line()}"


@pytest.mark.parametrize("preset_id", COMPARE)
def test_compare_preset_validates_with_two_networks(preset_id: str) -> None:
    preset = PRESETS[preset_id]
    chart = CompareChart.model_validate(
        {
            "source": preset.source,
            "form": preset.form,
            "query": dict(preset.query),
            "networks": ["a", "b"],
        }
    )

    assert chart.form == preset.form


@pytest.mark.parametrize("preset_id", COMPARE)
def test_compare_preset_renders_on_the_scenarios_fixture(
    preset_id: str, stats_fixtures: FixtureStore
) -> None:
    preset = PRESETS[preset_id]
    f = stats_fixtures.get("scenarios")
    args = (preset.source, dict(preset.query), f.records, f.networks, preset.form)
    if preset_id in ABSENT:
        with pytest.raises(UnprocessableError):
            render_payload(*args)
        return
    payload = render_payload(*args)

    assert isinstance(payload.data, TableData)
    assert payload.data.rows
