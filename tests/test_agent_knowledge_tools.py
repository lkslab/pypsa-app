"""Knowledge retrieval tools and the honesty gates they enforce.

The tools are thin over the resolver, so these tests run against the same
fixture knowledge tree and never clone. `knowledge_tools._ready` is primed with
the fixture root so `ensure_knowledge` is skipped. What is worth pinning here
is the shape the model sees, coverage before carriers, one model section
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

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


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

    assert list(card)[:3] == ["coverage", "approach", "pitfalls"]
    assert set(card) == {
        "coverage",
        "approach",
        "pitfalls",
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
