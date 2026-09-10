"""Knowledge retrieval tools and the honesty gates they enforce.

The tools are thin over the resolver, so these tests run against the same
fixture cookbook tree. What is worth pinning here is the shape the model sees,
coverage before recipes, one model section instead of a whole card, and the
notes that stop the assistant from promising a v1 topic or a draft method.
"""

from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry

from agent import knowledge_tools
from agent.deps import TurnDeps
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
async def deps():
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

    assert [row["id"] for row in rows] == ["alpha", "beta"]
    assert rows[0]["coverage"] == "ready"


async def test_topic_card_leads_with_the_coverage_gates(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "alpha")

    assert list(card)[:2] == ["coverage", "gap_assessment"]
    assert card["schema_version"] == 2
    assert card["recipes"] == ["generation_conversion/wind"]
    assert card["methods"] == ["flat"]
    assert card["version_anchor"] == "308c7397"
    assert "usable" not in card


async def test_topic_card_on_a_v1_card_is_marked_unusable(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "beta")

    assert list(card)[:2] == ["coverage", "gap_assessment"]
    assert card["schema_version"] == 1
    assert card["usable"] is False
    assert card["note"] == (
        "This topic has no v2 wiring yet and cannot scope a study. Say so and stop."
    )
    assert "recipes" not in card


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


async def test_method_verified_carries_no_draft_note(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method_impl(deps, "pypsa-eur", "flat")

    assert method["status"] == "verified"
    assert method["family"] == "comparison"
    assert method["section"]["statistic"] == "optimal_capacity"
    assert "note" not in method


async def test_method_draft_carries_the_draft_note(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method_impl(deps, "pypsa-eur", "dir")

    assert method["status"] == "draft"
    assert method["note"] == (
        "Draft on this model: it does not exist for promises to the user."
    )
    assert method["section"]["groupby"] == ["carrier"]


async def test_method_without_an_executable_spec_is_retryable(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="no executable"):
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


# --- missing installation ------------------------------------------------------


async def test_missing_tree_surfaces_as_a_retry(deps: TurnDeps, tmp_path: Path) -> None:
    deps.knowledge = KnowledgeConfig(root=str(tmp_path))

    with pytest.raises(ModelRetry, match="missing from this installation"):
        await knowledge_tools.list_topics_impl(deps, "pypsa-eur")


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
