"""Registry loader, contracted against a mini policy registry fixture.

The loader is a pure seam, a root directory in and rows out. The fixture
tree under tests/fixtures/knowledge/policy carries the real
headers and a handful of hand-picked rows, enough to exercise bloc union,
scenario ranking and year bracketing without the real multi-thousand-row
tables.
"""

from pathlib import Path

import pytest

from agent.registry import (
    RegistryError,
    coverage,
    expand_technology,
    query,
    record_ids,
    registry_dir,
    resolve_technology,
    technologies_present,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


def test_registry_dir_is_policy(tmp_path: Path) -> None:
    assert registry_dir(tmp_path) == tmp_path / "policy"


# --- resolve_technology -------------------------------------------------


def test_resolve_technology_maps_alias_to_canonical() -> None:
    assert resolve_technology(FIXTURE_ROOT, "offshore") == "wind_offshore"


def test_resolve_technology_unknown_token_is_none() -> None:
    assert resolve_technology(FIXTURE_ROOT, "warp") is None


def test_resolve_technology_is_case_insensitive() -> None:
    assert resolve_technology(FIXTURE_ROOT, "OFFSHORE") == "wind_offshore"


# --- expand_technology ---------------------------------------------------


def test_expand_technology_covers_the_prefixed_family() -> None:
    assert expand_technology(FIXTURE_ROOT, "wind power") == [
        "wind",
        "wind_offshore",
        "wind_onshore",
    ]


def test_expand_technology_aggregate_covers_its_group() -> None:
    family = expand_technology(FIXTURE_ROOT, "renewables")

    assert family[0] == "renewables"
    assert {"solar", "wind_offshore", "wind_onshore", "wind"} <= set(family)
    assert "coal" not in family


def test_expand_technology_leaf_is_itself() -> None:
    assert expand_technology(FIXTURE_ROOT, "offshore") == ["wind_offshore"]


def test_expand_technology_unknown_is_empty() -> None:
    assert expand_technology(FIXTURE_ROOT, "warp") == []


# --- technologies_present ------------------------------------------------


def test_technologies_present_lists_the_country_and_bloc_tokens() -> None:
    assert technologies_present(FIXTURE_ROOT, "DE", "targets") == [
        "ALL",
        "wind_offshore",
        "wind_onshore",
    ]


def test_technologies_present_unknown_country_is_empty() -> None:
    assert technologies_present(FIXTURE_ROOT, "XX", "targets") == []


# --- query: targets, year bracketing ------------------------------------


def test_query_accepts_a_collection_of_technologies() -> None:
    rows = query(
        FIXTURE_ROOT, "DE", "targets", technology=["wind_offshore", "wind_onshore"]
    )

    assert {r["technology"] for r in rows} == {"wind_offshore", "wind_onshore"}


def test_query_targets_off_milestone_year_brackets_the_nearest_rows() -> None:
    rows = query(FIXTURE_ROOT, "DE", "targets", year=2035, technology="wind_offshore")

    assert {r["year"] for r in rows} == {"2030", "2045"}
    assert all(r["_flag"] == "nearest" for r in rows)


def test_query_targets_exact_year_returns_only_the_exact_row() -> None:
    rows = query(FIXTURE_ROOT, "DE", "targets", year=2030, technology="wind_offshore")

    assert len(rows) == 1
    assert rows[0]["year"] == "2030"
    assert rows[0]["_flag"] == "exact"


# --- query: bloc union ---------------------------------------------------


def test_query_targets_de_includes_the_eu_row_tagged_via() -> None:
    rows = query(FIXTURE_ROOT, "DE", "targets", technology="ALL")

    eu_rows = [r for r in rows if r["country"] == "EU"]
    assert len(eu_rows) == 1
    assert eu_rows[0]["_via"] == "European Union (27)"


def test_query_targets_ng_excludes_the_eu_row() -> None:
    rows = query(FIXTURE_ROOT, "NG", "targets", technology="ALL")

    assert all(r["country"] != "EU" for r in rows)
    assert any(r["country"] == "NG" for r in rows)


# --- query: scenario filter -----------------------------------------------


def test_query_targets_scenario_filters_case_insensitively() -> None:
    rows = query(FIXTURE_ROOT, "DE", "targets", scenario="wam")

    assert len(rows) == 1
    assert rows[0]["scenario"] == "WAM"


def test_query_targets_without_scenario_prefers_the_best_ranked_row() -> None:
    """The DE 2030 offshore group carries both a legislated and an announced
    row. Unscoped, `_SCEN_RANK`'s min() must pick the legislated one."""
    rows = query(FIXTURE_ROOT, "DE", "targets", year=2030, technology="wind_offshore")

    assert len(rows) == 1
    assert rows[0]["scenario"] == "legislated"
    assert rows[0]["value"] == "30"


# --- coverage --------------------------------------------------------------


def test_coverage_reads_the_star_rollup_per_table() -> None:
    cov = coverage(FIXTURE_ROOT, "DE")

    assert cov["targets"] == "complete"
    assert cov["regulation"] == "complete"
    assert cov["assets"] == "missing"
    assert cov["subsidies"] == "missing"


def test_coverage_unknown_country_is_all_missing() -> None:
    cov = coverage(FIXTURE_ROOT, "XX")

    assert set(cov.values()) == {"missing"}


# --- record_ids --------------------------------------------------------------


def test_record_ids_regulation_holds_the_coal_id() -> None:
    ids = record_ids(FIXTURE_ROOT, "regulation")

    assert "DE-coal-phaseout-2038-kvbg" in ids


# --- country code handling ---------------------------------------------------


def test_query_lowercase_country_works() -> None:
    rows = query(FIXTURE_ROOT, "de", "targets", technology="wind_offshore", year=2030)

    assert len(rows) == 1


def test_query_rejects_a_non_two_letter_country() -> None:
    with pytest.raises(RegistryError):
        query(FIXTURE_ROOT, "deu", "targets")


def test_coverage_rejects_a_non_two_letter_country() -> None:
    with pytest.raises(RegistryError):
        coverage(FIXTURE_ROOT, "deu")


# --- missing table -----------------------------------------------------------


def test_query_missing_table_file_raises_registry_error(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    (root / "policy").mkdir(parents=True)

    with pytest.raises(RegistryError, match="targets"):
        query(root, "DE", "targets")


# --- bracketing tie-break -----------------------------------------------


def test_query_targets_brackets_pick_one_row_when_years_tie(tmp_path: Path) -> None:
    """Two rows sharing a bracket-side year must not crash the sort.

    Their dicts are not orderable, so the sort must key on the year alone.
    """
    tables_dir = tmp_path / "knowledge" / "policy"
    tables_dir.mkdir(parents=True)
    header = "record_id,country,technology,metric,unit,basis,year,scenario\n"
    rows = (
        "id-a,DE,wind_offshore,capacity,GW,,2020,legislated\n"
        "id-b,DE,wind_offshore,capacity,GW,,2020,legislated\n"
    )
    (tables_dir / "targets.csv").write_text(header + rows, encoding="utf-8")
    (tables_dir / "blocs.csv").write_text(
        "bloc,member,bloc_name,kind,notes\n", encoding="utf-8"
    )

    rows_out = query(tmp_path / "knowledge", "DE", "targets", year=2025)

    assert len(rows_out) == 1
    assert rows_out[0]["record_id"] in {"id-a", "id-b"}
    assert rows_out[0]["_flag"] == "nearest"
