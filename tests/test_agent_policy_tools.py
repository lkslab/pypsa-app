"""Policy registry tools and the trimming they apply to raw registry rows.

The tools are thin over `agent.registry`, so these tests run against the same
mini policy registry fixture the registry tests use. What is worth pinning
here is the shape the model sees: the prefetch a dispatch reads before the
model runs (which tables, which technologies ride along, how it renders),
and the follow-up query, rows capped and trimmed to model-facing columns
with empty strings dropped.
"""

import shutil
from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry

from agent import policy_tools
from agent.deps import TurnDeps
from agent.registry import RegistryError
from agent_contract.schemas import KnowledgeConfig

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
        )


def _with_registry(deps: TurnDeps, tmp_path: Path) -> Path:
    """A private copy of the fixture registry the test may rewrite."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_ROOT, root)
    deps.knowledge = KnowledgeConfig(root=str(root))
    return root / "policy"


# --- prefetch -------------------------------------------------------------


async def test_prefetch_reads_targets_and_regulation_narrowed_to_the_family(
    deps: TurnDeps,
) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, ["de"], ["wind power"])

    assert prefetch.countries == ["DE"]
    assert prefetch.coverage["DE"]["targets"] == "complete"
    assert prefetch.technologies == ["wind", "wind_offshore", "wind_onshore"]
    assert prefetch.unresolved == []
    # subsidies has no coverage roll-up for DE in the fixture, assets is
    # never read: only the two always-on tables land.
    assert set(prefetch.tables) == {"targets", "regulation"}
    targets = prefetch.tables["targets"]
    assert {r["technology"] for r in targets.rows} == {
        "wind_offshore",
        "wind_onshore",
        "ALL",
    }
    assert targets.total == len(targets.rows)
    assert targets.present == ["ALL", "wind_offshore", "wind_onshore"]
    for row in targets.rows:
        assert "" not in row.values()
        assert "country" not in row
        assert "retrieved" not in row


async def test_prefetch_economy_wide_rows_ride_along(deps: TurnDeps) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, ["DE"], ["coal"])

    regulation = prefetch.tables["regulation"]
    ids = {r["record_id"] for r in regulation.rows}
    assert "DE-coal-phaseout-2038-kvbg" in ids
    assert "DE-R-KSG" in ids
    # The EU climate law reaches DE through the bloc union, tagged.
    eu = next(r for r in prefetch.tables["targets"].rows if r.get("_via"))
    assert eu["record_id"] == "EU-ALL-emissions-2030-climatelaw"


async def test_prefetch_without_technologies_reads_whole_tables(
    deps: TurnDeps,
) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, ["DE"], [])

    assert prefetch.technologies == []
    assert set(prefetch.tables) == {"targets", "regulation"}
    assert {r["technology"] for r in prefetch.tables["targets"].rows} == {
        "ALL",
        "wind_offshore",
        "wind_onshore",
    }


async def test_prefetch_lists_unresolved_tokens_instead_of_raising(
    deps: TurnDeps,
) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, ["DE"], ["warp", "coal"])

    assert prefetch.unresolved == ["warp"]
    assert prefetch.technologies == ["coal"]


async def test_prefetch_reads_subsidies_only_with_technologies(
    deps: TurnDeps, tmp_path: Path
) -> None:
    table_dir = _with_registry(deps, tmp_path)
    with (table_dir / "coverage.csv").open("a", encoding="utf-8") as f:
        f.write("DE,subsidies,*,2023,2023,1,1,1,2026-07-25,complete,\n")
        f.write("DE,assets,*,2025,2025,1,1,1,2026-07-25,complete,\n")

    narrowed = await policy_tools.prefetch_policy(deps, ["DE"], ["offshore"])
    whole = await policy_tools.prefetch_policy(deps, ["DE"], [])

    assert set(narrowed.tables) == {"targets", "regulation", "subsidies"}
    assert [r["record_id"] for r in narrowed.tables["subsidies"].rows] == [
        "DE-wind_offshore-auction-2023-windseeg"
    ]
    assert set(whole.tables) == {"targets", "regulation"}


async def test_prefetch_for_several_countries_keeps_the_country_column(
    deps: TurnDeps,
) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, ["DE", "NG"], [])

    assert prefetch.countries == ["DE", "NG"]
    assert prefetch.all_countries is False
    assert prefetch.coverage["NG"]["targets"] == "seed"
    targets = prefetch.tables["targets"]
    assert {r["country"] for r in targets.rows} >= {"DE", "NG"}
    # Regulation is collected for DE only, so NG's rows are not read.
    assert all(r["country"] == "DE" for r in prefetch.tables["regulation"].rows)
    text = policy_tools.render_prefetch(prefetch)
    assert text.startswith("Registry coverage for DE, NG:")
    assert "- targets: DE complete, NG seed," in text
    assert "- regulation: DE complete, NG missing," in text


async def test_prefetch_for_all_countries_reads_the_bloc_and_counts_nations(
    deps: TurnDeps,
) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, "all", ["coal"])

    assert prefetch.all_countries is True
    assert prefetch.countries == ["EU"]
    targets = prefetch.tables["targets"]
    assert [r["record_id"] for r in targets.rows] == [
        "EU-ALL-emissions-2030-climatelaw"
    ]
    assert targets.rows[0]["country"] == "EU"
    assert prefetch.tables["regulation"].rows == []
    # The fixture tree has cards for DE and FR; only DE has targets collected.
    assert prefetch.national["targets"] == {"complete": 1, "missing": 1}
    text = policy_tools.render_prefetch(prefetch)
    assert text.startswith(
        "Registry coverage for every country the model covers, read at the EU level:"
    )
    assert "- targets: 1 bloc-level rows match, technologies present: ALL; " in text
    assert "national rows collected for 1 of 2 countries (1 complete)" in text
    assert "- regulation: 0 bloc-level rows match" in text
    assert "query_policy with one country code" in text


async def test_prefetch_for_all_countries_without_a_bloc_reads_no_rows(
    deps: TurnDeps,
) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, "all", [], model="pypsa-earth")

    assert prefetch.countries == []
    assert prefetch.tables["targets"].rows == []
    assert policy_tools.render_prefetch(prefetch).startswith(
        "Registry coverage for every country the model covers:"
    )


async def test_prefetch_missing_registry_raises_registry_error_without_a_path(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    (root / "policy").mkdir(parents=True)
    deps.knowledge = KnowledgeConfig(root=str(root))

    with pytest.raises(RegistryError) as exc_info:
        await policy_tools.prefetch_policy(deps, ["DE"], [])

    assert str(tmp_path) not in str(exc_info.value)


async def test_render_prefetch_carries_coverage_rows_and_gaps(deps: TurnDeps) -> None:
    prefetch = await policy_tools.prefetch_policy(deps, ["DE"], ["offshore", "warp"])

    text = policy_tools.render_prefetch(prefetch)

    assert text.startswith("Registry coverage for DE:")
    assert "- targets: complete," in text
    assert "technologies present: ALL, wind_offshore, wind_onshore" in text
    assert "- assets: missing, not collected" in text
    assert "Rows narrowed to: wind_offshore" in text
    assert "Not in the taxonomy" in text
    assert "warp" in text
    assert "\ntargets rows:\n" in text
    assert "record_id: DE-wind_offshore-capacity-2030-windseeg" in text
    assert "source_url: https://www.gesetze-im-internet.de/windseeg" in text
    assert "Showing the first" not in text


async def test_render_prefetch_caps_rows_with_a_narrowing_note(
    deps: TurnDeps, tmp_path: Path
) -> None:
    table_dir = _with_registry(deps, tmp_path)
    header = (table_dir / "regulation.csv").read_text().splitlines()[0]
    padding = "".join(
        f"DE-pad-{i},DE,solar,solar,Pad {i},law,in_force,2020,,,Fixture,"
        "https://example.org,2026-01-01,med,2026-01-01,\n"
        for i in range(45)
    )
    (table_dir / "regulation.csv").write_text(header + "\n" + padding)

    prefetch = await policy_tools.prefetch_policy(deps, ["DE"], [])
    text = policy_tools.render_prefetch(prefetch)

    assert prefetch.tables["regulation"].total == 45
    assert len(prefetch.tables["regulation"].rows) == policy_tools.ROW_CAP
    assert "Showing the first 40 of 45 rows" in text


# --- query: the follow-up -------------------------------------------------


async def test_query_defaults_to_every_collected_table(deps: TurnDeps) -> None:
    result = await policy_tools.query_policy_impl(
        deps, "de", tables=None, technologies=None, year=None, scenario=None
    )

    assert result["country"] == "DE"
    assert result["technologies"] == []
    assert set(result["tables"]) == {"targets", "regulation"}
    regulation = result["tables"]["regulation"]
    assert regulation["total"] == len(regulation["rows"])
    assert regulation["note"] == ""


async def test_query_reaches_assets_when_asked(deps: TurnDeps) -> None:
    result = await policy_tools.query_policy_impl(
        deps,
        "DE",
        tables=["assets"],
        technologies=["offshore"],
        year=None,
        scenario=None,
    )

    assert result["technologies"] == ["wind_offshore"]
    rows = result["tables"]["assets"]["rows"]
    assert [r["record_id"] for r in rows] == ["DE-wind_offshore-borkum3-2025"]
    for row in rows:
        assert "" not in row.values()
        assert "country" not in row
        assert "lat" not in row


async def test_query_targets_off_milestone_year_returns_trimmed_nearest_rows(
    deps: TurnDeps,
) -> None:
    result = await policy_tools.query_policy_impl(
        deps,
        "DE",
        tables=["targets"],
        technologies=["wind_offshore"],
        year=2035,
        scenario=None,
    )

    rows = result["tables"]["targets"]["rows"]
    assert {r["year"] for r in rows} == {"2030", "2045"}
    assert all(r["_flag"] == "nearest" for r in rows)


async def test_query_empty_table_names_the_technologies_present(
    deps: TurnDeps,
) -> None:
    result = await policy_tools.query_policy_impl(
        deps,
        "DE",
        tables=["targets"],
        technologies=["coal"],
        year=None,
        scenario=None,
    )

    targets = result["tables"]["targets"]
    assert targets["total"] == 0
    assert targets["rows"] == []
    assert "Technologies present in targets: ALL, wind_offshore" in targets["note"]


async def test_query_unknown_technology_raises_model_retry(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="warp"):
        await policy_tools.query_policy_impl(
            deps,
            "DE",
            tables=["targets"],
            technologies=["warp"],
            year=None,
            scenario=None,
        )


async def test_query_missing_table_raises_model_retry_without_a_path(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    (root / "policy").mkdir(parents=True)
    deps.knowledge = KnowledgeConfig(root=str(root))

    with pytest.raises(ModelRetry) as exc_info:
        await policy_tools.query_policy_impl(
            deps, "DE", tables=["targets"], technologies=None, year=None, scenario=None
        )

    assert str(root) not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)


async def test_query_missing_taxonomy_raises_model_retry_without_a_path(
    deps: TurnDeps, tmp_path: Path
) -> None:
    """expand_technology's RegistryError must surface as a ModelRetry too,
    same as query's, since it runs before `query` is ever reached."""
    table_dir = _with_registry(deps, tmp_path)
    (table_dir / "technology_taxonomy.csv").unlink()

    with pytest.raises(ModelRetry) as exc_info:
        await policy_tools.query_policy_impl(
            deps,
            "DE",
            tables=["targets"],
            technologies=["offshore"],
            year=None,
            scenario=None,
        )

    assert str(table_dir) not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)
