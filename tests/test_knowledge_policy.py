"""Policy handle, contracted against a mini policy fixture."""

import os
import shutil
from pathlib import Path

import pytest

from knowledge import KnowledgeError, Policy
from tests.helpers.knowledge import FIXTURE_TREE, fixture_policy

POLICY = fixture_policy()


def test_resolve_technology_maps_alias_to_canonical() -> None:
    assert POLICY.resolve_technology("offshore") == "wind_offshore"


def test_resolve_technology_unknown_token_is_none() -> None:
    assert POLICY.resolve_technology("warp") is None


def test_resolve_technology_is_case_insensitive() -> None:
    assert POLICY.resolve_technology("OFFSHORE") == "wind_offshore"


def test_query_targets_off_milestone_year_brackets_the_nearest_rows() -> None:
    rows = POLICY.query("DE", "targets", year=2035, technology="wind_offshore")

    assert {r["year"] for r in rows} == {"2030", "2045"}
    assert all(r["_flag"] == "nearest" for r in rows)


def test_query_targets_exact_year_returns_only_the_exact_row() -> None:
    rows = POLICY.query("DE", "targets", year=2030, technology="wind_offshore")

    assert len(rows) == 1
    assert rows[0]["year"] == "2030"
    assert rows[0]["_flag"] == "exact"


def test_query_targets_de_includes_the_eu_row_tagged_via() -> None:
    rows = POLICY.query("DE", "targets", technology="ALL")

    eu_rows = [r for r in rows if r["country"] == "EU"]
    assert len(eu_rows) == 1
    assert eu_rows[0]["_via"] == "European Union (27)"


def test_query_targets_ng_excludes_the_eu_row() -> None:
    rows = POLICY.query("NG", "targets", technology="ALL")

    assert all(r["country"] != "EU" for r in rows)
    assert any(r["country"] == "NG" for r in rows)


def test_query_targets_scenario_filters_case_insensitively() -> None:
    rows = POLICY.query("DE", "targets", scenario="wam")

    assert len(rows) == 1
    assert rows[0]["scenario"] == "WAM"


def test_query_targets_without_scenario_prefers_the_best_ranked_row() -> None:
    """Unscoped, the DE 2030 offshore group yields the legislated row."""
    rows = POLICY.query("DE", "targets", year=2030, technology="wind_offshore")

    assert len(rows) == 1
    assert rows[0]["scenario"] == "legislated"
    assert rows[0]["value"] == "30"


def test_coverage_reads_the_star_rollup_per_table() -> None:
    cov = POLICY.coverage("DE")

    assert cov["targets"] == "complete"
    assert cov["regulation"] == "complete"
    assert cov["assets"] == "missing"
    assert cov["subsidies"] == "missing"


def test_coverage_unknown_country_is_all_missing() -> None:
    cov = POLICY.coverage("XX")

    assert set(cov.values()) == {"missing"}


def test_query_lowercase_country_works() -> None:
    rows = POLICY.query("de", "targets", technology="wind_offshore", year=2030)

    assert len(rows) == 1


def test_query_rejects_a_non_two_letter_country() -> None:
    with pytest.raises(KnowledgeError):
        POLICY.query("deu", "targets")


def test_coverage_rejects_a_non_two_letter_country() -> None:
    with pytest.raises(KnowledgeError):
        POLICY.coverage("deu")


def test_query_missing_table_file_raises_without_a_path(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    (root / "policy").mkdir(parents=True)

    with pytest.raises(KnowledgeError, match="targets") as exc:
        Policy(root).query("DE", "targets")

    assert str(tmp_path) not in str(exc.value)


def test_query_targets_brackets_pick_one_row_when_years_tie(tmp_path: Path) -> None:
    """Two rows sharing a bracket-side year must not crash the sort."""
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

    rows_out = Policy(tmp_path / "knowledge").query("DE", "targets", year=2025)

    assert len(rows_out) == 1
    assert rows_out[0]["record_id"] in {"id-a", "id-b"}
    assert rows_out[0]["_flag"] == "nearest"


def test_open_needs_a_policy_directory(tmp_path: Path) -> None:
    assert Policy.open(FIXTURE_TREE) == Policy(FIXTURE_TREE)
    assert Policy.open(tmp_path) is None
    assert Policy.open(None) is None


def test_a_rewritten_table_is_reread(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE / "policy", root / "policy")
    policy = Policy(root)
    before = policy.query("DE", "targets", technology="wind_offshore", year=2030)
    path = root / "policy" / "targets.csv"
    path.write_text(path.read_text().replace("legislated", "wem"))
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 10))

    after = policy.query("DE", "targets", technology="wind_offshore", year=2030)

    assert before[0]["scenario"] == "legislated"
    assert after[0]["scenario"] != "legislated"
