"""Knowledge retrieval tools and the honesty gates they enforce.

The tools read the turn's bound `Knowledge` handle over the fixture tree. What
is worth pinning is the shape the model sees: the honest parts of a topic first,
one model section instead of a whole card, retries that name the next call
instead of a path, and a toolset gated on the turn's handle.
"""

import shutil
from pathlib import Path

import pytest
from pydantic_ai import ModelRetry

from knowledge import Knowledge
from pypsa_app.backend.agent import knowledge_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.services.charts.presets import PRESETS
from tests.support.agent import bare_deps, run_context, tool_names
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge, fixture_policy

KNOWLEDGE_TOOLS = {
    "list_topics",
    "get_topic_card",
    "list_carriers",
    "get_carrier",
    "get_method",
    "get_data_quality",
    "get_input_figures",
}


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(knowledge=fixture_knowledge(), policy=fixture_policy())


def earth(deps: TurnDeps) -> TurnDeps:
    deps.knowledge = fixture_knowledge("pypsa-earth")
    return deps


# --- visibility gate --------------------------------------------------------


async def test_knowledge_tools_exposed_with_a_knowledge_handle(
    deps: TurnDeps,
) -> None:
    assert KNOWLEDGE_TOOLS <= await tool_names(deps)


async def test_knowledge_tools_hidden_without_a_knowledge_handle(
    deps: TurnDeps,
) -> None:
    deps.knowledge = None

    names = await tool_names(deps)

    assert names & KNOWLEDGE_TOOLS == set()
    assert {"read_report", "save_report"} <= names


@pytest.mark.parametrize("name", sorted(KNOWLEDGE_TOOLS))
def test_no_knowledge_tool_has_a_model_parameter(name: str) -> None:
    schema = knowledge_tools.toolset.tools[name].function_schema.json_schema
    assert "model" not in schema.get("properties", {})


# --- topics -----------------------------------------------------------------


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics(run_context(deps))

    assert [row["id"] for row in rows] == ["alpha"]
    assert rows[0]["title"] == "Onshore wind expansion"
    assert rows[0]["question"].startswith("How much onshore wind")
    assert set(rows[0]) == {"id", "title", "question"}


async def test_list_topics_leaves_out_topics_without_a_section_for_the_model(
    deps: TurnDeps,
) -> None:
    rows = await knowledge_tools.list_topics(run_context(earth(deps)))

    assert [row["id"] for row in rows] == ["alpha", "beta"]


async def test_topic_card_leads_with_the_honest_parts(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    assert list(card) == [
        "approach",
        "trade_offs",
        "limitations",
        "id",
        "title",
        "question",
        "when_to_use",
        "methods",
        "defaults",
        "presets",
        "version_anchor",
    ]
    assert card["methods"][0]["id"] == "flat"
    assert card["version_anchor"] == {"ref": "308c7397", "date": "2026-09-01"}
    for gone in ("coverage", "rank", "schema_version", "usable", "note", "plots"):
        assert gone not in card


async def test_topic_card_is_the_session_models_section(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(earth(deps)), "alpha")

    assert card["approach"].startswith("Onshore wind is built from")
    assert card["version_anchor"] is None


async def test_topic_card_carries_the_presets_its_plots_name(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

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
        await knowledge_tools.get_topic_card(run_context(deps), "gamma")


async def test_topic_card_for_the_wrong_model_names_the_models_it_covers(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry) as exc:
        await knowledge_tools.get_topic_card(run_context(deps), "beta")

    assert "it covers: pypsa-earth" in str(exc.value)
    assert "Do not carry it over to pypsa-eur" in str(exc.value)


# --- carriers ---------------------------------------------------------------


async def test_list_carriers_groups_rows_by_book(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_carriers(run_context(deps))

    assert rows == {
        "generation_conversion": [
            {"id": "hydro", "title": "Hydro reservoirs and pumped storage"},
            {"id": "wind", "title": "Onshore and offshore wind generators"},
        ],
        "demand": [{"id": "electricity-load", "title": "Electricity load"}],
    }


async def test_list_carriers_skips_carriers_the_model_lacks(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_carriers(run_context(earth(deps)))

    assert [row["id"] for row in rows["generation_conversion"]] == ["wind"]
    assert rows["demand"] == []


async def test_carrier_returns_only_the_session_model_section(deps: TurnDeps) -> None:
    carrier = await knowledge_tools.get_carrier(run_context(deps), "wind")

    assert list(carrier) == [
        "id",
        "book",
        "title",
        "summary",
        "when_to_use",
        "section",
    ]
    assert carrier["book"] == "generation_conversion"
    assert "model" not in carrier["section"]
    assert (
        carrier["section"]["levers"][0]["key"] == "renewable.onwind.capacity_per_sqkm"
    )
    assert carrier["section"]["boundary"][0]["rung"] == "L1"
    assert "models" not in carrier


async def test_carrier_without_a_section_names_the_models_it_has(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry) as exc:
        await knowledge_tools.get_carrier(run_context(earth(deps)), "hydro")

    assert "carriers/hydro has no pypsa-earth section, it covers: pypsa-eur" in str(
        exc.value
    )
    assert "Do not carry it over to pypsa-earth" in str(exc.value)


async def test_carrier_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "solar")


async def test_carrier_in_the_wrong_book_is_a_miss(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "wind", "demand")


# --- methods ----------------------------------------------------------------


async def test_method_carries_no_status_or_note(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "flat")

    assert list(method) == [
        "id",
        "title",
        "family",
        "what",
        "when_to_use",
        "notes",
        "section",
    ]
    assert method["family"] == "comparison"
    assert method["notes"] == "Needs both networks solved with the same carriers."
    assert method["section"]["success_metric"][0]["name"] == "capacity-differs"
    assert "model" not in method["section"]
    assert "status" not in method
    assert "note" not in method


async def test_method_reads_a_directory_spec(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "dir")

    assert method["section"]["invalidates"] == ["solve_network"]


async def test_unknown_method_points_at_the_topic_card(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="get_topic_card"):
        await knowledge_tools.get_method(run_context(deps), "old")


async def test_method_without_a_section_for_the_model_stops_the_carry_over(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry, match="Do not carry it over to pypsa-earth"):
        await knowledge_tools.get_method(run_context(earth(deps)), "dir")


# --- data quality -----------------------------------------------------------


async def test_data_quality_accepts_a_lower_case_code(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_data_quality(run_context(deps), "de")

    assert card["name"] == "Germany"
    assert card["families"]["demand-balances"] == {"grade": "B"}
    assert "build_evidence" not in card


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality(run_context(deps), code)


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="FR"):
        await knowledge_tools.get_data_quality(run_context(deps), "fr")


# --- input figures ----------------------------------------------------------


async def test_get_input_figures_returns_the_models_files(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "inputs").mkdir()
    (root / "inputs" / "grids.yaml").write_text(
        "id: grids\ntitle: Grids\nmodels:\n"
        "  - model: pypsa-eur\n"
        '    version_anchor: {ref: abc1234, date: "2026-01-01"}\n    files:\n'
        "      - path: resources/{run}/base.csv\n        source: grid\n"
        "        shows: The grid\n        question: Where?\n"
        "        query: {variable: s_nom}\n"
    )
    deps.knowledge = Knowledge.open(root, "pypsa-eur")

    rows = await knowledge_tools.get_input_figures(run_context(deps))

    assert rows == [
        {
            "path": "resources/{run}/base.csv",
            "source": "grid",
            "shows": "The grid",
            "question": "Where?",
            "query": {"variable": "s_nom"},
        }
    ]


# --- card index -------------------------------------------------------------


def test_card_index_lists_each_card_under_its_kind_in_id_order() -> None:
    text = knowledge_tools.card_index(fixture_knowledge())

    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert lines == [
        (
            "- alpha: Onshore wind expansion — How much onshore wind does the model "
            "build and where?"
        ),
        (
            "- electricity-load [demand]: Electricity load — Hourly electricity demand "
            "per node and how it is scaled."
        ),
        (
            "- hydro [generation_conversion]: Hydro reservoirs and pumped storage — "
            "Hydro capacity and inflow, with its own take for every model."
        ),
        (
            "- wind [generation_conversion]: Onshore and offshore wind generators — "
            "Where wind generators come from, which config keys size them, and how "
            "to read their capacity factors."
        ),
        (
            "- dir: Curtailment share by carrier (diagnostic) — Divides curtailed "
            "energy by available energy per carrier over the full horizon."
        ),
        (
            "- flat: Compare optimal capacity across scenarios (comparison) — Reads "
            "optimal capacity per carrier from two solved networks and reports the "
            "difference."
        ),
    ]
    assert text.index("Topics:") < text.index("Carriers:") < text.index("Methods:")
    assert "pypsa-eur" in text


def test_card_index_leaves_out_cards_the_model_does_not_cover() -> None:
    text = knowledge_tools.card_index(fixture_knowledge("pypsa-earth"))

    ids = [line[2:].split(":")[0] for line in text.splitlines() if line[:2] == "- "]
    assert ids == ["alpha", "beta", "wind [generation_conversion]", "flat"]


def test_trigger_cuts_at_the_first_sentence_end() -> None:
    assert knowledge_tools._trigger("First one.  Second\n one.") == "First one."


def test_trigger_keeps_an_abbreviation_inside_the_sentence() -> None:
    text = "Scales demand, e.g. the heat load. Then more."
    assert knowledge_tools._trigger(text) == "Scales demand, e.g. the heat load."


def test_trigger_caps_an_overlong_sentence_at_a_word_boundary() -> None:
    text = " ".join(["word"] * 60) + "."

    trigger = knowledge_tools._trigger(text, cap=40)

    assert len(trigger) <= 40
    assert trigger.endswith("word…")


def test_index_instructions_absent_without_a_handle() -> None:
    assert knowledge_tools.index_instructions(run_context(bare_deps())) is None


async def test_index_drops_with_a_warning_on_a_malformed_card(
    deps: TurnDeps, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "topics" / "broken.yaml").write_text("id: broken\n")
    deps.knowledge = Knowledge.open(root, "pypsa-eur")

    assert knowledge_tools.index_instructions(run_context(deps)) is None
    assert "card index" in caplog.text
