"""The existing capacity by fuel (`inputs/plant_fleet.py`): the plant map's
companion in numbers, from the app's dataset store and no run."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.schemas.charts import PlantFleetQuery
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.catalogue import (
    input_definition,
    input_plot,
)
from pypsa_app.backend.services.charts.inputs.plant_fleet import SOURCE
from pypsa_app.backend.services.charts.titles import default_title
from tests.helpers.rundata import FIXTURE
from tests.helpers.settings import settings_override
from tests.helpers.storedata import write_demo_store

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def demo_store(tmp_path: Path, _restore_installed_settings: None) -> None:
    settings_override(data_dir=str(tmp_path))
    write_demo_store()


def _render(**query: Any) -> dict[str, Any]:
    return SOURCE.render("bar", PlantFleetQuery(**query), FIXTURE).model_dump()


def test_bars_sum_every_unit_of_the_countries_by_fuel() -> None:
    spec = _render(window={"countries": ["DE"]})
    option = spec["option"]
    [bars] = option["series"]
    kinds = [d["name"] for d in bars["data"]]
    values = [d["value"] for d in bars["data"]]
    assert values == sorted(values, reverse=True)  # the largest fleet first
    # coloured and named like the plant map's points
    assert all(
        d["colorKey"] == {"dimension": "plant_kind", "value": d["name"]}
        for d in bars["data"]
    )
    assert set(kinds) <= set(spec["carriers"])
    # the small wind turbines the map sums or leaves out count here
    assert "onwind" in kinds
    rows = {row[0]: row for row in spec["data"]["rows"]}
    assert dict(zip(kinds, values, strict=True)) == {
        k: pytest.approx(row[1] / 1000) for k, row in rows.items()
    }
    assert spec["unit"] == "GW"
    assert spec["encoding"]["x"] == "plant_kind"


def test_a_country_counts_past_its_frame_and_by_the_workflow_filter() -> None:
    spec = _render(window={"countries": ["DK"]})
    mw = {row[0]: row[1] for row in spec["data"]["rows"]}
    assert mw["offwind"] == pytest.approx(1000.0)  # far out in the North Sea
    assert mw["gas"] == pytest.approx(300.0)  # not the CCGT due in 2030
    notes = " ".join(spec["notes"])
    assert "offshore farms included" in notes
    assert "not yet in service" in notes


def test_a_bbox_counts_what_stands_inside_it() -> None:
    spec = _render(window={"bbox": [7.5, 53.2, 11.6, 55.3]})
    mw = {row[0]: row[1] for row in spec["data"]["rows"]}
    assert "offwind" not in mw or mw["offwind"] < 1000.0
    assert mw["coal"] > 0  # Esbjerg in Denmark and Flensburg in Germany
    assert any("inside the bbox" in n for n in spec["notes"])


def test_i07_is_the_fleet_on_its_own_framed_like_the_maps() -> None:
    plot = input_plot("i07-capacity-by-fuel")
    assert plot is not None
    definition = input_definition(plot, ["es", "pt"], "europe-2013-sarah3-era5")
    assert (definition.source, definition.form) == ("plant_fleet", "bar")
    assert definition.query == {"window": {"countries": ["ES", "PT"]}}
    assert default_title(definition) == "Existing capacity by fuel"
    europe = input_definition(plot, None, None)
    assert europe.query == {}
    # the plant map stays a map of its own
    map_plot = input_plot("i05-existing-power-plants")
    assert map_plot is not None
    assert input_definition(map_plot, ["ES"], None).source == "resource_map"
    assert parse_definition("plant_fleet", "bar", {}, []).networks == []
