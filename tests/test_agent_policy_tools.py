"""Policy registry tools and the trimming they apply to raw registry rows.

The tools are thin over `agent.registry`, so these tests run against the same
mini energy_brockhaus fixture the registry tests use and never clone.
`knowledge_tools._ready` is primed with the fixture root so `ensure_root`
never reaches git. What is worth pinning here is the shape the model sees:
coverage first, one table per call, rows capped and trimmed to model-facing
columns with empty strings dropped.
"""

import shutil
from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.models.test import TestModel

from agent import knowledge_tools, policy_tools, tools
from agent.deps import TurnDeps
from agent.schemas import KnowledgeConfig

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

POLICY_TOOLS = {"get_policy_coverage", "query_policy"}


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """A per-test readiness set, primed so no test reaches git."""
    primed = {str(FIXTURE_ROOT)}
    monkeypatch.setattr(knowledge_tools, "_ready", primed)
    return primed


@pytest.fixture
async def deps(ready: set[str]):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
        )


# --- visibility gate --------------------------------------------------------


async def _tool_names(deps: TurnDeps) -> set[str]:
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


async def test_policy_tools_exposed_with_a_knowledge_config(deps: TurnDeps) -> None:
    assert POLICY_TOOLS <= await _tool_names(deps)


async def test_policy_tools_hidden_without_a_knowledge_config(deps: TurnDeps) -> None:
    deps.knowledge = None

    names = await _tool_names(deps)

    assert names & POLICY_TOOLS == set()
    assert {"list_networks", "save_report"} <= names


# --- coverage -----------------------------------------------------------


async def test_coverage_returns_the_fixture_verdicts(deps: TurnDeps) -> None:
    result = await policy_tools.get_policy_coverage_impl(deps, "DE")

    assert result["country"] == "DE"
    assert result["coverage"]["targets"] == "complete"
    assert result["coverage"]["regulation"] == "complete"
    assert result["coverage"]["assets"] == "missing"
    assert result["coverage"]["subsidies"] == "missing"
    assert result["note"]


async def test_coverage_unknown_country_is_all_missing(deps: TurnDeps) -> None:
    result = await policy_tools.get_policy_coverage_impl(deps, "FR")

    assert set(result["coverage"].values()) == {"missing"}


# --- query: trimming and bracketing -----------------------------------------


async def test_query_targets_off_milestone_year_returns_trimmed_nearest_rows(
    deps: TurnDeps,
) -> None:
    result = await policy_tools.query_policy_impl(
        deps, "DE", "targets", year=2035, technology="wind_offshore", scenario=None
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
    result = await policy_tools.query_policy_impl(
        deps, "DE", "targets", year=None, technology="offshore", scenario=None
    )

    assert result["technology"] == "wind_offshore"


async def test_query_unknown_technology_raises_model_retry(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="warp"):
        await policy_tools.query_policy_impl(
            deps, "DE", "targets", year=None, technology="warp", scenario=None
        )


async def test_query_without_technology_returns_none(deps: TurnDeps) -> None:
    result = await policy_tools.query_policy_impl(
        deps, "DE", "regulation", year=None, technology=None, scenario=None
    )

    assert result["technology"] is None


# --- query: row cap -------------------------------------------------------


async def test_query_over_the_cap_returns_forty_rows_and_narrowing_note(
    deps: TurnDeps, ready: set[str], tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_ROOT, root)
    table_dir = root / "data" / "energy_brockhaus"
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
    ready.add(str(root))
    deps.knowledge = KnowledgeConfig(root=str(root))

    result = await policy_tools.query_policy_impl(
        deps, "DE", "assets", year=None, technology=None, scenario=None
    )

    assert result["total"] == 45
    assert len(result["rows"]) == policy_tools.ROW_CAP
    assert "narrow" in result["note"].lower()


# --- query: missing table ---------------------------------------------------


async def test_query_missing_table_raises_model_retry_without_a_path(
    deps: TurnDeps, ready: set[str], tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    (root / "data" / "energy_brockhaus").mkdir(parents=True)
    ready.add(str(root))
    deps.knowledge = KnowledgeConfig(root=str(root))

    with pytest.raises(ModelRetry) as exc_info:
        await policy_tools.query_policy_impl(
            deps, "DE", "targets", year=None, technology=None, scenario=None
        )

    assert str(root) not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)


async def test_query_missing_taxonomy_raises_model_retry_without_a_path(
    deps: TurnDeps, ready: set[str], tmp_path: Path
) -> None:
    """resolve_technology's RegistryError must surface as a ModelRetry too,
    same as query's, since it runs before `query` is ever reached."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_ROOT, root)
    (root / "data" / "energy_brockhaus" / "technology_taxonomy.csv").unlink()
    ready.add(str(root))
    deps.knowledge = KnowledgeConfig(root=str(root))

    with pytest.raises(ModelRetry) as exc_info:
        await policy_tools.query_policy_impl(
            deps, "DE", "targets", year=None, technology="offshore", scenario=None
        )

    assert str(root) not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)
