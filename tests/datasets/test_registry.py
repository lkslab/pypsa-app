"""The dataset registry, the pinned version rule and the store's layout."""

from __future__ import annotations

import httpx
import pytest

from pypsa_app.backend.services.datasets import versions
from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.registry import DATASETS, dataset_spec
from pypsa_app.backend.services.datasets.store import (
    dataset_dir,
    dataset_state,
    read_manifest,
    store_root,
)
from pypsa_app.backend.services.datasets.versions import (
    archive_url,
    parse_defaults,
    parse_versions,
    pinned_defaults,
    resolve_version,
    select_version,
)
from tests.helpers.datasets import (
    BALANCE_VERSION,
    CONFIG_YAML,
    COSTS_VERSION,
    DH_VERSION,
    EMISSION_VERSION,
    INDUSTRY_VERSION,
    NUTS3_VERSION,
    PIN,
    VERSIONS_CSV,
    seed_pinned,
    write_dataset,
)


def test_every_kept_dataset_has_files_and_a_cap() -> None:
    for spec in DATASETS.values():
        assert spec.files
        assert spec.byte_cap > 0
        for zip_name, members in spec.unpack.items():
            assert zip_name in spec.archive_files
            assert set(members.values()) <= set(spec.files)


def test_latest_picks_the_supported_row_of_the_configured_source() -> None:
    rows = parse_versions(VERSIONS_CSV)
    osm = select_version(rows, "osm", source="archive", version="latest")
    assert osm is not None
    assert (osm.version, osm.source) == ("0.7", "archive")
    older = select_version(rows, "osm", source="archive", version="0.6")
    assert older is not None
    assert older.version == "0.6"
    # A version tagged not-supported is never picked, even by name.
    assert (
        select_version(rows, "powerplants", source="archive", version="0.7.0") is None
    )
    assert select_version(rows, "gebco", source="archive", version="latest") is None


def test_the_last_duplicate_row_wins() -> None:
    text = (
        VERSIONS_CSV
        + "osm,0.7,archive,latest supported,2026-03-01,,https://mirror/osm/0.7\n"
    )
    osm = select_version(
        parse_versions(text), "osm", source="archive", version="latest"
    )
    assert osm is not None
    assert osm.url == "https://mirror/osm/0.7"


def test_defaults_carry_countries_cutout_and_one_row_per_dataset() -> None:
    defaults = parse_defaults(PIN, VERSIONS_CSV, CONFIG_YAML)
    assert defaults.default_cutout == "europe-2013-sarah3-era5"
    assert "NO" in defaults.countries
    assert {"osm", "powerplants", "corine", "population_count"} <= set(
        defaults.versions
    )
    assert "cell_capacity_factor" not in defaults.versions
    assert defaults.powerplants_filter is not None
    assert "DateIn < 2026" in defaults.powerplants_filter
    assert defaults.distribution_key == {"gdp": 0.6, "population": 0.4}
    # the onshore land rules, in the fork's dict and list forms
    assert defaults.land_rules is not None
    wind, solar = defaults.land_rules["onwind"], defaults.land_rules["solar"]
    assert 24 in wind.allowed
    assert 1 not in wind.allowed
    assert wind.distance == 1000.0
    assert wind.distance_codes == frozenset(range(1, 7))
    assert 24 not in solar.allowed
    assert 1 in solar.allowed
    assert solar.distance == 0.0
    assert "offwind-ac" not in defaults.land_rules


def test_a_derived_dataset_is_named_by_the_rows_it_is_built_from() -> None:
    defaults = parse_defaults(PIN, VERSIONS_CSV, CONFIG_YAML)
    spec = dataset_spec("nuts3_population")
    assert spec is not None
    assert resolve_version(spec, None, defaults) == NUTS3_VERSION
    assert resolve_version(spec, "other", defaults) == "other"
    # the rows it is derived from are selected though the store keeps neither
    assert defaults.versions["jrc_ardeco"].version == "2021"
    sites = dataset_spec("industrial_sites")
    assert sites is not None
    assert resolve_version(sites, None, defaults) == INDUSTRY_VERSION
    for name, version in (
        ("dh_areas_map", DH_VERSION),
        ("geothermal_temperature", "limberger_temperature-2026"),
        ("energy_balance_summary", BALANCE_VERSION),
        ("emission_history", EMISSION_VERSION),
        ("costs", COSTS_VERSION),
    ):
        spec = dataset_spec(name)
        assert spec is not None
        assert resolve_version(spec, None, defaults) == version
    # the notes' config values come along
    assert defaults.settings["co2_budget.emissions_scope"] == "CO2"
    assert (
        defaults.settings["sector.district_heating.geothermal_geology.min_temperature"]
        == 70.0
    )
    cells = dataset_spec("cell_capacity_factor")
    assert cells is not None
    assert resolve_version(cells, None, defaults) == defaults.default_cutout


def test_archive_url_takes_a_file_url_or_a_folder() -> None:
    rows = parse_defaults(PIN, VERSIONS_CSV, CONFIG_YAML).versions
    plants = dataset_spec("powerplants")
    corine = dataset_spec("corine")
    osm = dataset_spec("osm")
    assert plants is not None
    assert corine is not None
    assert osm is not None
    assert archive_url(
        rows["powerplants"], "powerplants.csv", plants.archive_files
    ) == ("https://data.pypsa.org/workflows/eur/powerplants/0.8.1/powerplants.csv")
    assert archive_url(rows["corine"], "corine.zip", corine.archive_files) == (
        "https://data.pypsa.org/workflows/eur/corine/v18_5/corine.zip"
    )
    assert archive_url(rows["osm"], "lines.csv", osm.archive_files) == (
        "https://data.pypsa.org/workflows/eur/osm/0.7/lines.csv"
    )
    # technology-data: one table per year in the version's folder
    costs = dataset_spec("costs")
    assert costs is not None
    assert costs.files[0] == "costs_2020.csv"
    assert costs.files[-1] == "costs_2050.csv"
    assert archive_url(rows["costs"], "costs_2030.csv", costs.archive_files) == (
        "https://data.pypsa.org/workflows/eur/costs/v0.15.0/costs_2030.csv"
    )


def test_pinned_defaults_read_the_stores_copy_without_a_fetch() -> None:
    seed_pinned()
    defaults = pinned_defaults()
    assert defaults.pin == PIN
    assert defaults.versions["corine"].version == "v18_5"


def test_pinned_defaults_fetch_once_and_keep_the_copy() -> None:
    asked: list[str] = []

    def fetch(url: str) -> str:
        asked.append(url)
        return VERSIONS_CSV if url.endswith("versions.csv") else CONFIG_YAML

    previous = versions.set_fetcher(fetch)
    try:
        first = pinned_defaults()
        versions.clear_memo()
        again = pinned_defaults()
    finally:
        versions.set_fetcher(previous)
    assert first == again
    assert len(asked) == 2
    assert all(f"/lkslab/pypsa-eur/{PIN}/" in url for url in asked)
    assert (store_root() / "versions" / PIN / "versions.csv").is_file()


def test_pinned_defaults_without_copy_or_network_refuse() -> None:
    with pytest.raises(DatasetError, match="could not be read"):
        pinned_defaults()


def test_a_pin_that_is_not_a_commit_is_refused() -> None:
    with pytest.raises(DatasetError, match="not a commit"):
        pinned_defaults("../main")


def test_state_reads_a_complete_version_as_present() -> None:
    write_dataset("powerplants", "0.8.1", {"powerplants.csv": b"id,Name\n"})
    state = dataset_state("powerplants", "0.8.1")
    assert state.present
    assert state.size == len(b"id,Name\n")
    assert state.files["powerplants.csv"].name == "powerplants.csv"
    manifest = read_manifest("powerplants", "0.8.1")
    assert manifest is not None
    assert manifest.files[0].sha256


def test_state_reads_a_partial_version_as_missing() -> None:
    folder = write_dataset("osm", "0.7")
    (folder / "lines.csv").write_bytes(b"truncated, longer than recorded")
    state = dataset_state("osm", "0.7")
    assert not state.present
    assert "not fetched yet" in (state.reason or "")
    (folder / "lines.csv").unlink()
    assert not dataset_state("osm", "0.7").present


def test_state_says_fetching_and_handles_an_unknown_version() -> None:
    assert "being fetched" in (
        dataset_state("corine", "v18_5", fetching=True).reason or ""
    )
    assert not dataset_state("corine", None).present


def test_names_and_versions_must_be_plain() -> None:
    with pytest.raises(DatasetError):
        dataset_dir("osm", "../etc")
    with pytest.raises(DatasetError):
        dataset_state("nonsense", "1")


def test_the_suite_never_fetches() -> None:
    with pytest.raises(httpx.ConnectError):
        versions._fetcher("https://example.org")
