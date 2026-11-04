"""A dataset store for tests: the pinned fork's two files and dataset versions
written under the test's data dir, never fetched."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from pypsa_app.backend.services.datasets import versions
from pypsa_app.backend.services.datasets.registry import dataset_spec
from pypsa_app.backend.services.datasets.store import (
    Manifest,
    ManifestFile,
    now,
    store_root,
    write_manifest,
)
from pypsa_app.backend.workflows.profile import get_profile

if TYPE_CHECKING:
    from pathlib import Path

PIN = get_profile("pypsa-eur").pinned_ref  # type: ignore[union-attr]

VERSIONS_CSV = """\
dataset,version,source,tags,added,note,url
osm,0.7,archive,latest supported,2026-02-12,,https://data.pypsa.org/workflows/eur/osm/0.7
osm,0.6,archive,supported,2026-01-13,,https://data.pypsa.org/workflows/eur/osm/0.6
osm,0.7,primary,latest supported,2026-02-12,,https://zenodo.org/records/18619025/files
powerplants,0.8.1,archive,latest supported,2026-02-12,,https://data.pypsa.org/workflows/eur/powerplants/0.8.1/powerplants.csv
powerplants,0.7.0,archive,deprecated not-supported,2026-01-20,,https://data.pypsa.org/workflows/eur/powerplants/0.7.0
corine,v18_5,archive,latest supported,2026-01-13,,https://data.pypsa.org/workflows/eur/corine/v18_5/corine.zip
population_count,2018-11-01,archive,latest supported,2026-01-13,,https://data.pypsa.org/workflows/eur/population_count/2018-11-01/ppp_2019_1km_Aggregated.tif
eu_nuts2021,2021-01-01,archive,latest supported,2026-01-13,,https://data.pypsa.org/workflows/eur/eu_nuts2021/2021-01-01/ref-nuts-2021-01m.geojson.zip
jrc_ardeco,2021,archive,latest supported,2026-01-13,,https://data.pypsa.org/workflows/eur/jrc_ardeco/2021
eutl_data_package,v3,primary,latest supported,2026-10-26,,https://zenodo.org/records/23208374/files/eutl_data_package_2026-10-07.zip
naei_point_sources,2024,primary,latest supported,2026-10-26,,https://naei.energysecurity.gov.uk/sites/default/files/2026-10/NAEIPointsSources_2024.xlsx
dh_areas,341.5,archive,latest supported,2026-01-13,,https://data.pypsa.org/workflows/eur/dh_areas/341.5/dh_areas.gpkg
limberger_temperature,2026,primary,latest supported,2026-10-10,,https://zenodo.org/records/22149195/files/temperature_voxel.nc
eurostat_balances,2026-02,archive,latest supported,2026-02-09,,https://data.pypsa.org/workflows/eur/eurostat_balances/2026-02/nrg_bal_c
jrc_idees,2023-v1,archive,latest supported,2026-02-09,,https://data.pypsa.org/workflows/eur/jrc_idees/2023-v1/JRC-IDEES-2023.zip
eea_ghg_inventory,v33,primary,latest supported,2026-10-26,,https://sdi.eea.europa.eu/datashare/s/fcKN2f9KK2AsARD/download?path=%2F&files=UNFCCC_33_csv.zip
ghg_emissions,v23,archive,latest supported,2026-01-13,,https://data.pypsa.org/workflows/eur/ghg_emissions/v23/UNFCCC_v23.csv
costs,v0.15.0,archive,latest supported,2026-06-09,,https://data.pypsa.org/workflows/eur/costs/v0.15.0
costs,v0.14.0,archive,supported,2026-02-13,,https://data.pypsa.org/workflows/eur/costs/v0.14.0
"""
# The version the population per NUTS3 region is named by under these rows.
NUTS3_VERSION = "eu_nuts2021-2021-01-01_jrc_ardeco-2021"
# ... and the industrial sites.
INDUSTRY_VERSION = "eutl_data_package-v3_naei_point_sources-2024"
# ... and the four store tables of the heat maps and the history charts.
DH_VERSION = "dh_areas-341.5"
TEMPERATURE_VERSION = "limberger_temperature-2026"
BALANCE_VERSION = "eurostat_balances-2026-02"
EMISSION_VERSION = "eea_ghg_inventory-v33_ghg_emissions-v23"
INDUSTRY_HEAT_VERSION = "jrc_idees-2023-v1"
# ... and technology-data's cost tables.
COSTS_VERSION = "v0.15.0"

CONFIG_YAML = """\
countries: ['AL', 'AT', 'DE', 'DK', 'ES', 'FR', 'NO', 'PT']
atlite:
  default_cutout: europe-2013-sarah3-era5
data:
  osm:
    source: archive
    version: latest
  powerplants:
    source: archive
    version: latest
  corine:
    source: archive
    version: latest
  population_count:
    source: archive
    version: latest
  eu_nuts2021:
    source: archive
    version: latest
  jrc_ardeco:
    source: archive
    version: latest
  eutl_data_package:
    source: primary
    version: latest
  naei_point_sources:
    source: primary
    version: latest
  dh_areas:
    source: archive
    version: latest
  limberger_temperature:
    source: primary
    version: latest
  jrc_idees:
    source: archive
    version: latest
  eurostat_balances:
    source: archive
    version: latest
  eea_ghg_inventory:
    source: primary
    version: latest
  ghg_emissions:
    source: archive
    version: latest
  costs:
    source: archive
    version: latest
sector:
  district_heating:
    dh_areas:
      buffer: 1000
      handle_missing_countries: fill
    geothermal_geology:
      depths: [1.0, 2.0, 3.0, 4.0]
      min_temperature: 70.0
      hydrothermal_max_depth: 3.0
  enhanced_geothermal:
    min_temperature: 150.0
co2_budget:
  emissions_scope: CO2
energy:
  energy_totals_year: 2023
  base_emissions_year: 1990
renewable:
  onwind:
    corine:
      grid_codes: [12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26,
        27, 28, 29, 31, 32]
      distance: 1000.0
      distance_grid_codes: [1, 2, 3, 4, 5, 6]
  offwind-ac:
    corine: false
  solar:
    corine: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19,
      20, 26, 31, 32]
load:
  distribution_key:
    gdp: 0.6
    population: 0.4
electricity:
  powerplants_filter: >-
    (DateOut > 2025 or DateOut != DateOut)
    and (DateIn < 2026 or DateIn != DateIn)
"""


def seed_pinned(
    pin: str = PIN, versions_csv: str = VERSIONS_CSV, config: str = CONFIG_YAML
) -> Path:
    """Write the pinned fork's two files where `pinned_defaults` reads them."""
    folder = store_root() / "versions" / pin
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "versions.csv").write_text(versions_csv)
    (folder / "config.default.yaml").write_text(config)
    versions.clear_memo()
    return folder


def write_dataset(
    name: str,
    version: str,
    files: dict[str, bytes] | None = None,
    *,
    origin: str = "archive",
) -> Path:
    """Write one complete dataset version: `files` (default: a placeholder per
    registry file) and its manifest."""
    spec = dataset_spec(name)
    assert spec is not None
    contents = files if files is not None else dict.fromkeys(spec.files, b"x")
    folder = store_root() / name / version
    folder.mkdir(parents=True, exist_ok=True)
    entries = []
    for file_name, data in contents.items():
        (folder / file_name).write_bytes(data)
        entries.append(
            ManifestFile(
                name=file_name, size=len(data), sha256=hashlib.sha256(data).hexdigest()
            )
        )
    write_manifest(
        Manifest(
            dataset=name,
            version=version,
            source="archive",
            url="https://data.pypsa.org/test",
            origin=origin,
            fetched_at=now(),
            files=entries,
        )
    )
    return folder
