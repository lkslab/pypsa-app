"""Policy registry tools and the trimming they apply to raw registry rows.

The tools are thin over `agent.registry`, so these tests run against the same
mini policy fixture the registry tests use. What is worth pinning
here is the shape the model sees,
coverage first, one table per call, rows capped and trimmed to model-facing
columns with empty strings dropped.
"""

import shutil
from pathlib import Path

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.models.test import TestModel

from pypsa_app.backend.agent import policy_tools, primary, projections
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.turn import KnowledgeConfig
from tests.helpers.agent import bare_deps, run_context

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

POLICY_TOOLS = {"get_policy_coverage", "query_policy"}


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(
        knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT), model="pypsa-eur")
    )


# --- visibility gate --------------------------------------------------------


async def _tool_names(deps: TurnDeps) -> set[str]:
    model = TestModel(call_tools=[], custom_output_text="ok")
    await primary.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


async def test_policy_tools_always_visible(deps: TurnDeps) -> None:
    assert POLICY_TOOLS <= await _tool_names(deps)


async def test_policy_tools_stay_exposed_without_a_knowledge_model(
    deps: TurnDeps,
) -> None:
    deps.knowledge = KnowledgeConfig(root=str(FIXTURE_ROOT))

    assert POLICY_TOOLS <= await _tool_names(deps)


async def test_policy_tools_without_a_knowledge_config_retry(deps: TurnDeps) -> None:
    deps.knowledge = None

    assert POLICY_TOOLS <= await _tool_names(deps)
    with pytest.raises(ModelRetry, match="knowledge base is not available"):
        await policy_tools.get_policy_coverage(run_context(deps), "DE")


# --- coverage -----------------------------------------------------------


async def test_coverage_returns_the_fixture_verdicts(deps: TurnDeps) -> None:
    result = await policy_tools.get_policy_coverage(run_context(deps), "DE")

    assert result["country"] == "DE"
    assert result["coverage"]["targets"] == "complete"
    assert result["coverage"]["regulation"] == "complete"
    assert result["coverage"]["assets"] == "missing"
    assert result["coverage"]["subsidies"] == "missing"
    assert result["note"]


async def test_coverage_unknown_country_is_all_missing(deps: TurnDeps) -> None:
    result = await policy_tools.get_policy_coverage(run_context(deps), "FR")

    assert set(result["coverage"].values()) == {"missing"}


# --- query: trimming and bracketing -----------------------------------------


async def test_query_targets_off_milestone_year_returns_trimmed_nearest_rows(
    deps: TurnDeps,
) -> None:
    result = await policy_tools.query_policy(
        run_context(deps),
        "DE",
        "targets",
        year=2035,
        technology="wind_offshore",
        scenario=None,
    )

    assert result["country"] == "DE"
    assert result["table"] == "targets"
    assert result["technology"] == "wind_offshore"
    assert result["total"] == len(result["rows"])
    rows = result["rows"]
    assert {r["year"] for r in rows} == {"2030", "2045"}
    assert all(r["_flag"] == "nearest" for r in rows)
    for row in rows:
        assert "" not in row.values()
        assert "country" not in row
        assert "retrieved" not in row
        assert "last_updated" not in row


async def test_query_resolves_a_technology_alias(deps: TurnDeps) -> None:
    result = await policy_tools.query_policy(
        run_context(deps),
        "DE",
        "targets",
        year=None,
        technology="offshore",
        scenario=None,
    )

    assert result["technology"] == "wind_offshore"


async def test_query_unknown_technology_raises_model_retry(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="warp"):
        await policy_tools.query_policy(
            run_context(deps),
            "DE",
            "targets",
            year=None,
            technology="warp",
            scenario=None,
        )


async def test_query_without_technology_returns_none(deps: TurnDeps) -> None:
    result = await policy_tools.query_policy(
        run_context(deps), "DE", "regulation", year=None, technology=None, scenario=None
    )

    assert result["technology"] is None


# --- query: row cap -------------------------------------------------------


async def test_query_over_the_cap_returns_forty_rows_and_narrowing_note(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_ROOT, root)
    table_dir = root / "policy"
    header = (
        "record_id,country,technology,model_carrier,asset_name,operator,"
        "capacity_value,capacity_unit,status,year,retire_year,lat,lon,source,"
        "source_url,retrieved,confidence,last_updated,notes,stage\n"
    )
    row_lines = "".join(
        f"DE-pad-{i},DE,wind_offshore,offwind,Padding Asset {i},Operator,{i},MW,"
        "operational,2020,,0,0,Fixture,https://example.org,2026-01-01,med,"
        "2026-01-01,,commercial\n"
        for i in range(45)
    )
    (table_dir / "assets.csv").write_text(header + row_lines, encoding="utf-8")
    deps.knowledge = KnowledgeConfig(root=str(root), model="pypsa-eur")

    result = await policy_tools.query_policy(
        run_context(deps), "DE", "assets", year=None, technology=None, scenario=None
    )

    assert result["total"] == 45
    assert len(result["rows"]) == projections.ROW_CAP
    assert "narrow" in result["note"].lower()


# --- query: missing table ---------------------------------------------------


async def test_query_missing_table_raises_model_retry_without_a_path(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    (root / "policy").mkdir(parents=True)
    deps.knowledge = KnowledgeConfig(root=str(root), model="pypsa-eur")

    with pytest.raises(ModelRetry) as exc_info:
        await policy_tools.query_policy(
            run_context(deps),
            "DE",
            "targets",
            year=None,
            technology=None,
            scenario=None,
        )

    assert str(root) not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)


async def test_query_missing_taxonomy_raises_model_retry_without_a_path(
    deps: TurnDeps, tmp_path: Path
) -> None:
    """resolve_technology's RegistryError must surface as a ModelRetry too,
    same as query's, since it runs before `query` is ever reached."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_ROOT, root)
    (root / "policy" / "technology_taxonomy.csv").unlink()
    deps.knowledge = KnowledgeConfig(root=str(root), model="pypsa-eur")

    with pytest.raises(ModelRetry) as exc_info:
        await policy_tools.query_policy(
            run_context(deps),
            "DE",
            "targets",
            year=None,
            technology="offshore",
            scenario=None,
        )

    assert str(root) not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)
