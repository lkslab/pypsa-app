"""The datasets the app keeps, by their name in the fork's `data/versions.csv`.

Each spec names the files the store keeps for one version, what the archive
serves to make them (a zip is unpacked to the members named in `unpack`), and
a byte cap per download. A synthetic dataset has no versions.csv row: the app
precomputes it on a backend (`scripts/precompute_cell_cf.py`,
`scripts/precompute_nuts3_population.py`,
`scripts/precompute_industrial_sites.py`), its version is the weather cutout
it was computed from or the versions of the rows it is derived from, and the
only place to fetch it from is that backend's `.datasets/` folder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "CELL_CF_TECHS",
    "COST_YEARS",
    "DATASETS",
    "DatasetSpec",
    "dataset_spec",
]

_MB: Final = 1024 * 1024

# The technologies a weather cell's capacity factor is precomputed for.
CELL_CF_TECHS: Final = (
    "onwind",
    "offwind-ac",
    "offwind-dc",
    "offwind-float",
    "solar",
    "solar-hsat",
)


# The years technology-data tabulates its costs for, one file each.
COST_YEARS: Final = tuple(range(2020, 2051, 5))


@dataclass(frozen=True)
class DatasetSpec:
    """One dataset the store keeps."""

    name: str
    title: str
    files: tuple[str, ...]
    """The file names one version keeps in its folder."""
    byte_cap: int
    """The most one downloaded file may weigh."""
    downloads: tuple[str, ...] = ()
    """The archive's file names, when they differ from `files`."""
    unpack: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    """Per downloaded zip, its members to keep and the names they get."""
    synthetic: bool = False
    derived_from: tuple[str, ...] = ()
    """The versions.csv datasets a synthetic one is built from; its version
    names theirs (`<name>-<version>` joined by `_`), else it is a cutout."""
    script: str = "scripts/precompute_cell_cf.py"
    """The script that precomputes a synthetic dataset on a backend."""

    @property
    def archive_files(self) -> tuple[str, ...]:
        """What one version downloads from the archive."""
        return self.downloads or self.files


DATASETS: Final[Mapping[str, DatasetSpec]] = {
    spec.name: spec
    for spec in (
        DatasetSpec(
            name="osm",
            title="the prebuilt OpenStreetMap transmission grid",
            files=(
                "buses.csv",
                "lines.csv",
                "links.csv",
                "converters.csv",
                "transformers.csv",
            ),
            byte_cap=60 * _MB,
        ),
        DatasetSpec(
            name="powerplants",
            title="the powerplantmatching list of existing power plants",
            files=("powerplants.csv",),
            byte_cap=60 * _MB,
        ),
        DatasetSpec(
            name="corine",
            title="the CORINE land cover raster",
            files=("corine.tif",),
            byte_cap=150 * _MB,
            downloads=("corine.zip",),
            unpack={"corine.zip": {"corine/g250_clc06_V18_5.tif": "corine.tif"}},
        ),
        DatasetSpec(
            name="population_count",
            title="the WorldPop 1 km population raster",
            files=("ppp_2019_1km_Aggregated.tif",),
            byte_cap=40 * _MB,
        ),
        DatasetSpec(
            name="costs",
            title="the technology-data cost tables",
            files=tuple(f"costs_{year}.csv" for year in COST_YEARS),
            byte_cap=2 * _MB,
        ),
        DatasetSpec(
            name="nuts3_population",
            title="the population per NUTS3 region",
            files=("nuts3_population.geojson",),
            byte_cap=30 * _MB,
            synthetic=True,
            derived_from=("eu_nuts2021", "jrc_ardeco"),
            script="scripts/precompute_nuts3_population.py",
        ),
        DatasetSpec(
            name="industrial_sites",
            title="the industrial sites of the EU ETS and the NAEI",
            files=("industrial_sites.csv", "industrial_sites_left_out.csv"),
            byte_cap=10 * _MB,
            synthetic=True,
            derived_from=("eutl_data_package", "naei_point_sources"),
            script="scripts/precompute_industrial_sites.py",
        ),
        DatasetSpec(
            name="dh_areas_map",
            title="the district heating areas",
            files=("dh_areas.geojson", "district_heat_share.csv"),
            byte_cap=20 * _MB,
            synthetic=True,
            derived_from=("dh_areas",),
            script="scripts/precompute_input_tables.py",
        ),
        DatasetSpec(
            name="geothermal_temperature",
            title="the subsurface temperature at depth",
            files=("geothermal_temperature.nc",),
            byte_cap=30 * _MB,
            synthetic=True,
            derived_from=("limberger_temperature",),
            script="scripts/precompute_input_tables.py",
        ),
        DatasetSpec(
            name="energy_balance_summary",
            title="the final energy use by sector and carrier (Eurostat)",
            files=("energy_balance_summary.csv",),
            byte_cap=10 * _MB,
            synthetic=True,
            derived_from=("eurostat_balances",),
            script="scripts/precompute_input_tables.py",
        ),
        DatasetSpec(
            name="emission_history",
            title="the greenhouse gas emissions since 1990",
            files=("emission_history.csv",),
            byte_cap=10 * _MB,
            synthetic=True,
            derived_from=("eea_ghg_inventory", "ghg_emissions"),
            script="scripts/precompute_input_tables.py",
        ),
        DatasetSpec(
            name="industry_heat_demand",
            title="today's industrial heat demand by temperature band",
            files=("industry_heat_demand.csv",),
            byte_cap=4 * _MB,
            synthetic=True,
            derived_from=("jrc_idees",),
            script="scripts/precompute_input_tables.py",
        ),
        DatasetSpec(
            name="cell_capacity_factor",
            title="the capacity factor per weather cell",
            files=tuple(f"capacity_factor_{tech}.nc" for tech in CELL_CF_TECHS),
            byte_cap=5 * _MB,
            synthetic=True,
        ),
    )
}


def dataset_spec(name: str) -> DatasetSpec | None:
    """The spec of the dataset `name`, or None when the app keeps no such one."""
    return DATASETS.get(name)
