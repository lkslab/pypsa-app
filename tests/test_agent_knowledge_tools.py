"""Knowledge retrieval tools and the honesty gates they enforce.

The tools are thin over the projections, so these tests run against the same
fixture tree. What is worth pinning here is the wiring: the root comes from the
turn, loader failures become retries, and the toolset is gated on the turn's
knowledge config.
"""

from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry

from agent import knowledge_tools
from agent.deps import TurnDeps
from agent_contract.schemas import KnowledgeConfig
from tests.helpers.agent import run_context

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT), model="pypsa-eur"),
        )


# --- topics -----------------------------------------------------------------


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert [row["id"] for row in rows] == ["alpha"]
    assert set(rows[0]) == {"id", "title", "question"}


async def test_topic_card_leads_with_the_honest_parts(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "alpha")

    assert list(card)[:3] == ["approach", "trade_offs", "limitations"]
    assert card["methods"][0]["id"] == "flat"


async def test_topic_card_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No topic 'gamma'"):
        await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "gamma")


async def test_topic_card_for_the_wrong_model_retries_naming_the_right_one(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-earth"):
        await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "beta")


# --- carriers ---------------------------------------------------------------


async def test_list_carriers_groups_rows_by_book(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_carriers_impl(deps, "pypsa-eur")

    assert set(rows) == {"generation_conversion", "demand"}
    assert [row["id"] for row in rows["demand"]] == ["electricity-load"]


async def test_carrier_returns_only_the_requested_model_section(
    deps: TurnDeps,
) -> None:
    carrier = await knowledge_tools.get_carrier_impl(deps, "pypsa-eur", "wind", None)

    assert carrier["id"] == "wind"
    assert carrier["book"] == "generation_conversion"
    assert carrier["section"]["levers"][0]["key"].startswith("renewable.onwind")
    assert "models" not in carrier


async def test_carrier_without_a_section_names_the_models_it_has(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-eur"):
        await knowledge_tools.get_carrier_impl(deps, "pypsa-earth", "hydro", None)


async def test_carrier_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier_impl(deps, "pypsa-eur", "solar", None)


# --- methods ----------------------------------------------------------------


async def test_method_carries_no_status_or_note(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method_impl(deps, "pypsa-eur", "flat")

    assert method["family"] == "comparison"
    assert method["section"]["success_metric"][0]["name"] == "capacity-differs"
    assert "status" not in method
    assert "note" not in method


async def test_unknown_method_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="get_topic_card"):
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


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", code)


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="IT"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", "it")


# --- missing installation ------------------------------------------------------


async def test_missing_tree_surfaces_as_a_retry(deps: TurnDeps, tmp_path: Path) -> None:
    deps.knowledge = KnowledgeConfig(root=str(tmp_path), model="pypsa-eur")

    with pytest.raises(ModelRetry, match="missing from this installation"):
        await knowledge_tools.list_topics_impl(deps, "pypsa-eur")


KNOWLEDGE_TOOLS = {
    "list_topics",
    "get_topic_card",
    "list_carriers",
    "get_carrier",
    "get_method",
    "get_data_quality",
}


@pytest.mark.parametrize("name", sorted(KNOWLEDGE_TOOLS))
def test_model_is_optional_and_described(name: str) -> None:
    """A bare `list_topics` call must not cost a retry."""
    schema = knowledge_tools.knowledge_toolset.tools[name].function_schema.json_schema
    assert "model" not in schema.get("required", [])
    assert "session's model" in schema["properties"]["model"]["description"]


async def test_list_topics_defaults_to_the_session_model(deps: TurnDeps) -> None:
    assert deps.knowledge is not None
    deps.knowledge = KnowledgeConfig(root=deps.knowledge.root, model="pypsa-earth")
    tool = knowledge_tools.knowledge_toolset.tools["list_topics"]
    default = await tool.function(run_context(deps))
    explicit = await knowledge_tools.list_topics_impl(deps, "pypsa-earth")
    assert default == explicit
    assert default != await knowledge_tools.list_topics_impl(deps, "pypsa-eur")


# --- the study's countries --------------------------------------------------


def test_normalize_countries_upper_cases_and_dedupes() -> None:
    assert knowledge_tools.normalize_countries(["de", "FR", "de"]) == ["DE", "FR"]
    assert knowledge_tools.normalize_countries(" All ") == "all"


def test_render_countries_names_the_all_case() -> None:
    assert knowledge_tools.render_countries(["DE", "FR"]) == "DE, FR"
    assert "every country" in knowledge_tools.render_countries("all")


async def test_data_quality_for_a_few_countries_is_one_card_each(
    deps: TurnDeps,
) -> None:
    result = await knowledge_tools.study_data_quality_impl(
        deps, "pypsa-eur", ["de", "FR", "de"]
    )

    assert result["countries"] == ["DE", "FR"]
    assert result["cards"]["DE"]["name"] == "Germany"
    assert result["cards"]["DE"]["families"]["grid"] == "C"
    assert result["cards"]["FR"]["families"]["renewables-land"] == "D"
    assert "datasets" not in result["cards"]["DE"]
    assert result["cards"]["FR"]["absent"] == {
        "renewables-land": {
            "corine-landcover": (
                "Land cover is absent, so eligible land silently disappears."
            )
        }
    }
    assert "absent" not in result["cards"]["DE"]


async def test_data_quality_for_all_countries_rolls_up_per_family(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(knowledge_tools, "_PER_COUNTRY_CARDS_MAX", 1)

    result = await knowledge_tools.study_data_quality_impl(deps, "pypsa-eur", "all")

    assert result["countries"] == ["DE", "FR"]
    assert "cards" not in result
    assert result["families"]["grid"] == {
        "worst": "C",
        "by_grade": {"C": ["DE"], "B": ["FR"]},
    }
    assert result["families"]["renewables-land"]["worst"] == "D"
    assert result["families"]["renewables-land"]["absent"] == {
        "corine-landcover": ["FR"]
    }
    assert "absent" not in result["families"]["grid"]


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_study_data_quality_rejects_non_iso2_codes(
    deps: TurnDeps, code: str
) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.study_data_quality_impl(deps, "pypsa-eur", [code])


async def test_study_data_quality_rejects_an_empty_list_and_a_stray_string(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="'all'"):
        await knowledge_tools.study_data_quality_impl(deps, "pypsa-eur", [])
    with pytest.raises(ModelRetry, match="'all'"):
        await knowledge_tools.study_data_quality_impl(deps, "pypsa-eur", "europe")


async def test_study_data_quality_unknown_country_is_retryable(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="ZZ"):
        await knowledge_tools.study_data_quality_impl(deps, "pypsa-eur", ["zz"])
