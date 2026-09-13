"""Knowledge retrieval tools and the honesty gates they enforce.

The tools are thin over the resolver, so these tests run against the same
fixture knowledge tree. What is worth pinning here is the shape the model
sees, trade-offs and limitations before wiring, one model section instead of a
whole card, and the retry that stops the assistant from carrying a card over to a
model it has no section for.
"""

from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry

from agent import knowledge_tools
from agent.deps import TurnDeps
from agent.schemas import KnowledgeConfig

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


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics_impl(deps, "pypsa-eur")

    assert [row["id"] for row in rows] == ["alpha"]
    assert "coverage" not in rows[0]


async def test_list_topics_omits_topics_without_a_section_for_the_model(
    deps: TurnDeps,
) -> None:
    rows = await knowledge_tools.list_topics_impl(deps, "pypsa-earth")

    assert [row["id"] for row in rows] == ["beta"]


async def test_topic_card_leads_with_approach_trade_offs_and_limitations(
    deps: TurnDeps,
) -> None:
    card = await knowledge_tools.get_topic_card_impl(deps, "pypsa-eur", "alpha")

    assert list(card)[:3] == ["approach", "trade_offs", "limitations"]
    assert card["trade_offs"] == [
        "Siting detail costs nodes; a national total is fine at few nodes."
    ]
    assert card["limitations"] == [
        "Land eligibility is a documented assumption, not data."
    ]
    assert set(card) == {
        "approach",
        "trade_offs",
        "limitations",
        "id",
        "title",
        "question",
        "when_to_use",
        "methods",
        "defaults",
        "plots",
        "version_anchor",
    }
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


# --- carriers ---------------------------------------------------------------


async def test_carrier_returns_only_the_requested_model_section(
    deps: TurnDeps,
) -> None:
    card = await knowledge_tools.get_carrier_impl(
        deps, "pypsa-eur", "wind", "generation_conversion"
    )

    assert card["id"] == "wind"
    assert card["book"] == "generation_conversion"
    assert card["title"] == "Onshore and offshore wind generators"
    assert card["section"]["model"] == "pypsa-eur"
    assert "offwind-dc" in card["section"]["carriers"]
    assert "models" not in card


async def test_carrier_is_found_without_its_book(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_carrier_impl(deps, "pypsa-eur", "load")

    assert card["book"] == "demand"
    assert card["section"]["levers"][0]["key"] == "load.scale"


async def test_carrier_without_a_section_names_the_models_it_has(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="pypsa-eur"):
        await knowledge_tools.get_carrier_impl(deps, "pypsa-earth", "hydro")


async def test_carrier_unknown_slug_is_retryable_and_names_the_list(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match=r"solar.*list_carriers"):
        await knowledge_tools.get_carrier_impl(deps, "pypsa-eur", "solar")


async def test_list_carriers_returns_id_and_title_grouped_by_book(
    deps: TurnDeps,
) -> None:
    grouped = await knowledge_tools.list_carriers_impl(deps, "pypsa-earth")

    assert grouped == {
        "generation_conversion": [
            {"id": "wind", "title": "Onshore and offshore wind generators"}
        ],
        "demand": [{"id": "load", "title": "Electricity load"}],
    }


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


async def test_data_quality_for_a_few_countries_is_one_card_each(
    deps: TurnDeps,
) -> None:
    result = await knowledge_tools.get_data_quality_impl(
        deps, "pypsa-eur", ["de", "FR", "de"]
    )

    assert result["countries"] == ["DE", "FR"]
    assert result["cards"]["DE"]["name"] == "Germany"
    assert result["cards"]["DE"]["families"]["grid"] == "C"
    assert result["cards"]["FR"]["families"]["renewables-land"] == "D"
    assert "datasets" not in result["cards"]["DE"]


async def test_data_quality_for_all_countries_rolls_up_per_family(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(knowledge_tools, "_PER_COUNTRY_CARDS_MAX", 1)

    result = await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", "all")

    assert result["countries"] == ["DE", "FR"]
    assert "cards" not in result
    assert result["families"]["grid"] == {
        "worst": "C",
        "by_grade": {"C": ["DE"], "B": ["FR"]},
    }
    assert result["families"]["renewables-land"]["worst"] == "D"


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", [code])


async def test_data_quality_rejects_an_empty_list_and_a_stray_string(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="'all'"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", [])
    with pytest.raises(ModelRetry, match="'all'"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", "europe")


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="ZZ"):
        await knowledge_tools.get_data_quality_impl(deps, "pypsa-eur", ["zz"])


# --- defaults --------------------------------------------------------------


async def test_list_topics_without_a_model_lists_pypsa_eur(deps: TurnDeps) -> None:
    default = await knowledge_tools.list_topics_impl(
        deps, knowledge_tools.DEFAULT_MODEL
    )
    explicit = await knowledge_tools.list_topics_impl(deps, "pypsa-eur")
    assert default == explicit
    assert default
