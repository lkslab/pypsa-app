"""Knowledge retrieval tools and the honesty gates they enforce.

The tools are thin over the resolver, so these tests run against the same
fixture knowledge tree and never clone. `knowledge_tools._ready` is primed with
the fixture root so `ensure_knowledge` is skipped. What is worth pinning here
is the shape the model sees, coverage before recipes, one model section
instead of a whole card, and the retry that stops the assistant from carrying
a card over to a model it has no section for.
"""

import asyncio
import time
from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry

from agent import knowledge, knowledge_tools
from agent.deps import TurnDeps
from agent.knowledge import KnowledgeError
from agent.schemas import KnowledgeConfig
from tests.helpers.agent import tool_names

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

KNOWLEDGE_TOOLS = {
    "list_topics",
    "get_topic_card",
    "get_recipe",
    "get_method",
    "get_data_quality",
}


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


async def test_knowledge_tools_exposed_with_a_knowledge_config(
    deps: TurnDeps,
) -> None:
    assert KNOWLEDGE_TOOLS <= await tool_names(deps)


async def test_knowledge_tools_hidden_without_a_knowledge_config(
    deps: TurnDeps,
) -> None:
    deps.knowledge = None

    names = await tool_names(deps)

    assert names & KNOWLEDGE_TOOLS == set()
    assert {"list_networks", "save_report"} <= names


# --- topics -----------------------------------------------------------------


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert [row["id"] for row in rows] == ["alpha"]
    assert rows[0]["coverage"] == "ready"


async def test_list_topics_omits_topics_without_a_section_for_the_model(
    deps: TurnDeps,
) -> None:
    rows = await knowledge_tools.list_topics_impl(deps, "pypsa-earth")

    assert [(row["id"], row["coverage"]) for row in rows] == [("beta", "partial")]


async def test_topic_card_leads_with_the_coverage_gates(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "alpha")

    assert list(card)[:2] == ["coverage", "gap_assessment"]
    assert set(card) == {
        "coverage",
        "gap_assessment",
        "id",
        "title",
        "question",
        "when_to_use",
        "recipes",
        "methods",
        "defaults",
        "plots",
        "version_anchor",
    }
    assert card["recipes"] == {"generation_conversion": ["wind"], "demand": []}
    assert card["methods"] == [{"id": "flat", "role": "primary"}]
    assert card["version_anchor"] == {"ref": "308c7397", "date": "2026-01-01"}


async def test_topic_card_without_a_section_for_the_model_names_the_covered_models(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="covers: pypsa-eur"):
        await knowledge_tools.get_topic_card_impl(deps, "pypsa-earth", "alpha")


async def test_topic_card_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No topic 'gamma'"):
        await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "gamma")


# --- recipes ----------------------------------------------------------------


async def test_recipe_returns_only_the_requested_model_section(
    deps: TurnDeps,
) -> None:
    recipe = await knowledge_tools.get_recipe_impl(
        deps, "pypsa-eur", "generation_conversion", "wind"
    )

    assert recipe["id"] == "wind"
    assert recipe["title"] == "Onshore and offshore wind generators"
    assert recipe["section"]["model"] == "pypsa-eur"
    assert "offwind-dc" in recipe["section"]["carriers"]
    assert "models" not in recipe


async def test_recipe_without_a_section_names_the_models_it_has(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-eur"):
        await knowledge_tools.get_recipe_impl(
            deps, "pypsa-earth", "generation_conversion", "hydro"
        )


async def test_recipe_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="solar"):
        await knowledge_tools.get_recipe_impl(
            deps, "pypsa-eur", "generation_conversion", "solar"
        )


# --- methods ----------------------------------------------------------------


async def test_method_returns_only_the_requested_model_section(
    deps: TurnDeps,
) -> None:
    method = await knowledge_tools.get_method_impl(deps, "pypsa-eur", "flat")

    assert "status" not in method
    assert "note" not in method
    assert method["family"] == "comparison"
    assert method["section"]["statistic"] == "optimal_capacity"


async def test_directory_method_resolves(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method_impl(deps, "pypsa-eur", "dir")

    assert "note" not in method
    assert method["section"]["groupby"] == ["carrier"]


async def test_method_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No method 'old'"):
        await knowledge_tools.get_method_impl(deps, "pypsa-eur", "old")


async def test_method_without_a_section_for_the_model_is_retryable(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-eur"):
        await knowledge_tools.get_method_impl(deps, "pypsa-earth", "dir")


# --- data quality -----------------------------------------------------------


async def test_data_quality_accepts_a_lower_case_code(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", "de")

    assert card["name"] == "Germany"
    assert card["scorecard"]["transmission"] == "fair"


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", code)


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="FR"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", "fr")


# --- fetch ------------------------------------------------------------------


async def test_fetch_failure_surfaces_as_a_retry(
    deps: TurnDeps, ready: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ready.clear()

    def boom(root: Path, token: str | None) -> Path:
        msg = "The knowledge base could not be fetched."
        raise KnowledgeError(msg)

    monkeypatch.setattr(knowledge, "ensure_knowledge", boom)

    with pytest.raises(ModelRetry, match="could not be fetched"):
        await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert ready == set()


async def test_fetch_runs_once_per_root(
    deps: TurnDeps, ready: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ready.clear()
    calls: list[Path] = []

    def record(root: Path, token: str | None) -> Path:
        calls.append(root)
        return root

    monkeypatch.setattr(knowledge, "ensure_knowledge", record)

    await knowledge_tools.list_topics_impl(deps, "pypsa-eur")
    await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert calls == [FIXTURE_ROOT]
    assert ready == {str(FIXTURE_ROOT)}


async def test_concurrent_first_calls_fetch_once(
    deps: TurnDeps, ready: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model opens a turn with parallel tool calls, only one may run git."""
    ready.clear()
    calls: list[Path] = []

    def slow(root: Path, token: str | None) -> Path:
        calls.append(root)
        time.sleep(0.05)
        return root

    monkeypatch.setattr(knowledge, "ensure_knowledge", slow)

    await asyncio.gather(
        knowledge_tools.list_topics_impl(deps, "pypsa-eur"),
        knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", "de"),
        knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "alpha"),
    )

    assert calls == [FIXTURE_ROOT]
    assert ready == {str(FIXTURE_ROOT)}


@pytest.mark.parametrize("name", sorted(KNOWLEDGE_TOOLS))
def test_model_defaults_to_pypsa_eur_and_is_described(name: str) -> None:
    """A bare `list_topics` call must not cost a retry: Europe is the default."""
    schema = knowledge_tools.knowledge_toolset.tools[name].function_schema.json_schema
    assert "model" not in schema.get("required", [])
    model = schema["properties"]["model"]
    assert model["default"] == "pypsa-eur"
    assert "pypsa-earth" in model["description"]


async def test_list_topics_without_a_model_lists_pypsa_eur(deps: TurnDeps) -> None:
    default = await knowledge_tools.list_topics_impl(
        deps, knowledge_tools.DEFAULT_MODEL
    )
    explicit = await knowledge_tools.list_topics_impl(deps, "pypsa-eur")
    assert default == explicit
    assert default


async def test_unpinned_root_is_read_in_place_without_a_fetch(
    deps: TurnDeps, ready: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """KNOWLEDGE_PINNED=false: the operator's working checkout, never reset."""
    ready.clear()

    def boom(root: Path, token: str | None) -> Path:
        msg = "must not fetch an unpinned root"
        raise AssertionError(msg)

    monkeypatch.setattr(knowledge, "ensure_knowledge", boom)
    deps.knowledge = KnowledgeConfig(root=str(FIXTURE_ROOT), pinned=False)

    topics = await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert topics
    assert ready == {str(FIXTURE_ROOT)}


async def test_unpinned_root_without_topics_is_a_retry(
    deps: TurnDeps, ready: set[str], tmp_path: Path
) -> None:
    ready.clear()
    deps.knowledge = KnowledgeConfig(root=str(tmp_path), pinned=False)

    with pytest.raises(ModelRetry, match="no topics"):
        await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert ready == set()
