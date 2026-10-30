"""Knowledge retrieval tools and the honesty gates they enforce.

The tools are thin over the projections, so these tests run against the same
fixture tree. What is worth pinning here is the wiring: the root comes from the
turn, loader failures become retries, and the toolset is gated on the turn's
knowledge config.
"""

from pathlib import Path

import pytest
from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import knowledge_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.turn import KnowledgeConfig
from pypsa_app.backend.services.charts.presets import PRESETS
from tests.helpers.agent import bare_deps, run_context, tool_names

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

KNOWLEDGE_TOOLS = {
    "list_topics",
    "get_topic_card",
    "list_carriers",
    "get_carrier",
    "get_method",
    "get_data_quality",
}


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(
        knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT), model="pypsa-eur")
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
    assert {"read_report", "save_report"} <= names


async def test_knowledge_tools_hidden_without_a_knowledge_model(
    deps: TurnDeps,
) -> None:
    deps.knowledge = KnowledgeConfig(root=str(FIXTURE_ROOT))

    names = await tool_names(deps)

    assert names & KNOWLEDGE_TOOLS == set()
    assert {"read_report", "save_report"} <= names


# --- topics -----------------------------------------------------------------


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics(run_context(deps), "pypsa-eur")

    assert [row["id"] for row in rows] == ["alpha"]
    assert set(rows[0]) == {"id", "title", "question"}


async def test_topic_card_leads_with_the_honest_parts(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha", "pypsa-eur")

    assert list(card)[:3] == ["approach", "trade_offs", "limitations"]
    assert card["methods"][0]["id"] == "flat"


async def test_topic_card_carries_the_presets_its_plots_name(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha", "pypsa-eur")

    preset = PRESETS["capacity_mix"]
    assert "plots" not in card
    assert card["presets"] == [
        {
            "id": "capacity_mix",
            "role": "the onshore wind build next to the other carriers",
            "purpose": preset.purpose,
            "source": preset.source,
            "form": preset.form,
            "query": dict(preset.query),
        }
    ]


async def test_topic_card_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No topic 'gamma'"):
        await knowledge_tools.get_topic_card(run_context(deps), "gamma", "pypsa-eur")


async def test_topic_card_for_the_wrong_model_retries_naming_the_right_one(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-earth"):
        await knowledge_tools.get_topic_card(run_context(deps), "beta", "pypsa-eur")


# --- carriers ---------------------------------------------------------------


async def test_list_carriers_groups_rows_by_book(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_carriers(run_context(deps), "pypsa-eur")

    assert set(rows) == {"generation_conversion", "demand"}
    assert [row["id"] for row in rows["demand"]] == ["electricity-load"]


async def test_carrier_returns_only_the_requested_model_section(
    deps: TurnDeps,
) -> None:
    carrier = await knowledge_tools.get_carrier(
        run_context(deps), "wind", None, "pypsa-eur"
    )

    assert carrier["id"] == "wind"
    assert carrier["book"] == "generation_conversion"
    assert carrier["section"]["levers"][0]["key"].startswith("renewable.onwind")
    assert "models" not in carrier


async def test_carrier_without_a_section_names_the_models_it_has(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-eur"):
        await knowledge_tools.get_carrier(
            run_context(deps), "hydro", None, "pypsa-earth"
        )


async def test_carrier_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "solar", None, "pypsa-eur")


# --- methods ----------------------------------------------------------------


async def test_method_carries_no_status_or_note(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "flat", "pypsa-eur")

    assert method["family"] == "comparison"
    assert method["section"]["success_metric"][0]["name"] == "capacity-differs"
    assert "status" not in method
    assert "note" not in method


async def test_unknown_method_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="get_topic_card"):
        await knowledge_tools.get_method(run_context(deps), "old", "pypsa-eur")


async def test_method_without_a_section_for_the_model_is_retryable(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-eur"):
        await knowledge_tools.get_method(run_context(deps), "dir", "pypsa-earth")


# --- data quality -----------------------------------------------------------


async def test_data_quality_accepts_a_lower_case_code(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_data_quality(run_context(deps), "de", "pypsa-eur")

    assert card["name"] == "Germany"


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality(run_context(deps), code, "pypsa-eur")


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="FR"):
        await knowledge_tools.get_data_quality(run_context(deps), "fr", "pypsa-eur")


# --- missing installation ------------------------------------------------------


async def test_missing_tree_surfaces_as_a_retry(deps: TurnDeps, tmp_path: Path) -> None:
    deps.knowledge = KnowledgeConfig(root=str(tmp_path), model="pypsa-eur")

    with pytest.raises(ModelRetry, match="missing from this installation"):
        await knowledge_tools.list_topics(run_context(deps), "pypsa-eur")


@pytest.mark.parametrize("name", sorted(KNOWLEDGE_TOOLS))
def test_model_is_optional_and_described(name: str) -> None:
    """A bare `list_topics` call must not cost a retry."""
    schema = knowledge_tools.toolset.tools[name].function_schema.json_schema
    assert "model" not in schema.get("required", [])
    assert "session's model" in schema["properties"]["model"]["description"]


async def test_list_topics_defaults_to_the_session_model(deps: TurnDeps) -> None:
    assert deps.knowledge is not None
    deps.knowledge = KnowledgeConfig(root=deps.knowledge.root, model="pypsa-earth")
    tool = knowledge_tools.toolset.tools["list_topics"]
    default = await tool.function(run_context(deps))
    explicit = await knowledge_tools.list_topics(run_context(deps), "pypsa-earth")
    assert default == explicit
    assert default != await knowledge_tools.list_topics(run_context(deps), "pypsa-eur")
