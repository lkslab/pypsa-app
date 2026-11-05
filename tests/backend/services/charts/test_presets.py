"""The preset table: its ids, that each template still renders, and the prose."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.charts import TableData
from pypsa_app.backend.services.charts.presets import PRESETS, Preset, presets_prose
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("comparison")


# ac_dc_meshed's AC buses carry no unit, so energy_balance reports none.
UNITLESS = {"dispatch_weeks"}


def test_presets_has_the_six_ids_in_order() -> None:
    assert list(PRESETS) == [
        "capacity_mix",
        "compare_system_cost",
        "dispatch_weeks",
        "marginal_prices",
        "price_duration",
        "price_heatmap",
    ]


@pytest.mark.parametrize("preset", PRESETS.values(), ids=list(PRESETS))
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
