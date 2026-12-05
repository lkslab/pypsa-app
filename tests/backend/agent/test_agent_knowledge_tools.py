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

from knowledge import Registry
from pypsa_app.backend.agent import knowledge_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.models import ModelSummary
from pypsa_app.backend.services.charts.presets import PRESETS
from tests.support.agent import (
    bare_deps,
    instructions_text,
    run_context,
    tool_names,
)
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge, fixture_policy
from tests.support.settings import settings_override

KNOWLEDGE_TOOLS = {
    "list_topics",
    "get_topic_card",
    "list_carriers",
    "get_carrier",
    "get_method",
    "get_quantity",
    "get_data_quality",
    "get_input_figures",
    "list_models",
}


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(knowledge=fixture_knowledge(), policy=fixture_policy())


def composed(rel: str, model: str = "alpha", root: Path = FIXTURE_TREE) -> str:
    """A card as the tools return it: the general file, then the model's."""
    general = (root / "general" / rel).read_text()
    own = (root / "models" / model / rel).read_text()
    return general + ("\n" if general.endswith("\n") else "\n\n") + own


def bind(deps: TurnDeps, tmp_path: Path, model: str) -> TurnDeps:
    """`deps` bound to `model` of the fixture registry plus a second model `beta`
    that covers the topics `alpha` and `beta` and the wind carrier only."""
    root = tmp_path / "registry"
    if not root.exists():
        _build_beta(root)
    deps.knowledge = Registry.open(root).knowledge(model)
    return deps


def _build_beta(root: Path) -> None:
    shutil.copytree(FIXTURE_TREE, root)
    source, target = root / "models" / "alpha", root / "models" / "beta"
    target.mkdir()
    (target / "model.yaml").write_text(
        (source / "model.yaml").read_text().replace("id: alpha", "id: beta")
    )
    (target / "topics").mkdir()
    for slug in ("alpha", "beta"):
        shutil.copy(source / "topics" / "alpha.md", target / "topics" / f"{slug}.md")
    wind = Path("carriers") / "generation_conversion" / "wind.md"
    (target / wind).parent.mkdir(parents=True)
    shutil.copy(source / wind, target / wind)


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


async def test_the_general_only_turn_still_offers_the_tools_and_the_index(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    names = await tool_names(deps)
    text = await instructions_text(deps)

    assert "list_models" in names
    assert "Card index, general tree only" in text
    assert "[no " not in text


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics(run_context(deps))

    assert [row["id"] for row in rows] == ["alpha", "beta"]
    assert rows[0]["title"] == "Onshore wind expansion"
    assert rows[0]["question"].startswith("How much onshore wind")
    assert set(rows[0]) == {"id", "title", "question", "covered"}


async def test_list_topics_flags_the_topics_the_model_has_no_section_for(
    deps: TurnDeps, tmp_path: Path
) -> None:
    both = await knowledge_tools.list_topics(run_context(bind(deps, tmp_path, "beta")))
    own = await knowledge_tools.list_topics(run_context(bind(deps, tmp_path, "alpha")))

    assert [(row["id"], row["covered"]) for row in both] == [
        ("alpha", True),
        ("beta", True),
    ]
    assert [(row["id"], row["covered"]) for row in own] == [
        ("alpha", True),
        ("beta", False),
    ]


async def test_list_topics_without_a_model_lists_the_general_tree(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    rows = await knowledge_tools.list_topics(run_context(deps))

    assert [(row["id"], row["covered"]) for row in rows] == [
        ("alpha", False),
        ("beta", False),
    ]


async def test_topic_card_is_the_file_text_and_its_presets(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    assert list(card) == ["card", "presets"]
    assert card["card"] == composed("topics/alpha.md")
    assert "## Limitations" in card["card"]


async def test_topic_card_is_the_general_card_then_the_models_own(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_topic_card(
        run_context(bind(deps, tmp_path, "beta")), "alpha"
    )

    assert card["card"] == composed("topics/alpha.md", "beta", tmp_path / "registry")


async def test_topic_card_carries_the_presets_its_plots_name(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    preset = PRESETS["capacity_mix"]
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


async def test_an_uncovered_topic_returns_the_concept_and_a_note(
    deps: TurnDeps,
) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "beta")

    assert card == {
        "card": (FIXTURE_TREE / "general" / "topics" / "beta.md").read_text(),
        "presets": [],
        "note": (
            "alpha has no section for this card; answer from the concept and "
            "say the model has no specifics."
        ),
    }


async def test_a_card_read_without_a_model_says_no_model_is_bound(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    assert card["presets"] == []
    assert card["note"].startswith("No model is bound")


# --- carriers ---------------------------------------------------------------


async def test_list_carriers_groups_rows_by_book(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_carriers(run_context(deps))

    assert rows == {
        "generation_conversion": [
            {
                "id": "hydro",
                "title": "Hydro reservoirs and pumped storage",
                "covered": True,
            },
            {
                "id": "wind",
                "title": "Onshore and offshore wind generators",
                "covered": True,
            },
        ],
        "demand": [
            {"id": "electricity-load", "title": "Electricity load", "covered": True}
        ],
    }


async def test_list_carriers_flags_the_carriers_the_model_lacks(
    deps: TurnDeps, tmp_path: Path
) -> None:
    rows = await knowledge_tools.list_carriers(
        run_context(bind(deps, tmp_path, "beta"))
    )

    assert [(r["id"], r["covered"]) for r in rows["generation_conversion"]] == [
        ("hydro", False),
        ("wind", True),
    ]
    assert [(r["id"], r["covered"]) for r in rows["demand"]] == [
        ("electricity-load", False)
    ]


async def test_carrier_returns_the_file_text(deps: TurnDeps) -> None:
    carrier = await knowledge_tools.get_carrier(run_context(deps), "wind")

    assert carrier == {"card": composed("carriers/generation_conversion/wind.md")}


async def test_carrier_without_a_section_returns_the_concept_and_a_note(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_carrier(
        run_context(bind(deps, tmp_path, "beta")), "hydro"
    )

    general = (
        FIXTURE_TREE / "general" / "carriers" / "generation_conversion" / "hydro.md"
    )
    assert card["card"] == general.read_text()
    assert card["presets"] == []
    assert card["note"].startswith("beta has no section for this card")


async def test_carrier_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "solar")


async def test_carrier_in_the_wrong_book_is_a_miss(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "wind", "demand")


# --- methods ----------------------------------------------------------------


async def test_method_returns_the_file_text(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "flat")

    assert method == {"card": composed("methods/flat.md")}


async def test_method_reads_a_flattened_spec(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "dir")

    assert method["card"].startswith("---\nid: dir\n")


async def test_unknown_method_points_at_the_topic_card(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="get_topic_card"):
        await knowledge_tools.get_method(run_context(deps), "old")


async def test_method_without_a_section_for_the_model_returns_a_note(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_method(
        run_context(bind(deps, tmp_path, "beta")), "dir"
    )

    assert card["note"].startswith("beta has no section for this card")
    assert card["card"] == (FIXTURE_TREE / "general" / "methods" / "dir.md").read_text()


# --- data quality -----------------------------------------------------------


async def test_data_quality_accepts_a_lower_case_code(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_data_quality(run_context(deps), "de")

    assert card == {
        "country": "DE",
        "name": "Germany",
        "families": {"demand-balances": "B"},
        "absent": [],
    }


_GRADED_DE = """\
country: DE
name: Germany
families:
  demand-balances: {grade: B, detail: {jrc-idees: A, eurostat-balances: B}}
  gas-h2-co2: {grade: D, detail: {scigrid-gas-network: D}}
datasets:
  jrc-idees: {grade: A, detail: JRC-IDEES workbook}
  eurostat-balances: {grade: B, detail: national rows}
  scigrid-gas-network: {grade: D, detail: no pipes}
  orphan-set: {grade: D}
fleet_evidence: {plants: 10}
"""


def _graded(deps: TurnDeps, tmp_path: Path) -> TurnDeps:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    card = root / "models" / "alpha" / "data_quality" / "countries" / "DE.yaml"
    card.write_text(_GRADED_DE)
    deps.knowledge = Registry.open(root).knowledge("alpha")
    return deps


async def test_data_quality_lists_family_grades_and_the_absent_datasets(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_data_quality(
        run_context(_graded(deps, tmp_path)), "DE"
    )

    assert card == {
        "country": "DE",
        "name": "Germany",
        "families": {"demand-balances": "B", "gas-h2-co2": "D"},
        "absent": [
            {
                "dataset": "scigrid-gas-network",
                "family": "gas-h2-co2",
                "detail": "no pipes",
            },
            {"dataset": "orphan-set", "family": None, "detail": None},
        ],
    }


async def test_data_quality_drills_down_into_one_family(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_data_quality(
        run_context(_graded(deps, tmp_path)), "DE", "demand-balances"
    )

    assert card == {
        "country": "DE",
        "name": "Germany",
        "family": "demand-balances",
        "grade": "B",
        "datasets": [
            {"dataset": "jrc-idees", "grade": "A", "detail": "JRC-IDEES workbook"},
            {"dataset": "eurostat-balances", "grade": "B", "detail": "national rows"},
        ],
    }


async def test_data_quality_unknown_family_names_the_families(
    deps: TurnDeps, tmp_path: Path
) -> None:
    with pytest.raises(ModelRetry, match="demand-balances, gas-h2-co2"):
        await knowledge_tools.get_data_quality(
            run_context(_graded(deps, tmp_path)), "DE", "grid"
        )


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality(run_context(deps), code)


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="FR"):
        await knowledge_tools.get_data_quality(run_context(deps), "fr")


# --- quantities -------------------------------------------------------------


async def test_get_quantity_returns_the_quantity_and_the_models_recipe(
    deps: TurnDeps,
) -> None:
    found = await knowledge_tools.get_quantity(run_context(deps), "system-cost")

    assert found["quantity"]["columns"] == ["component", "cost", "value"]
    assert found["recipe"]["how"] == "capital cost times capacity"
    assert "def system_cost" in found["recipe"]["code"]
    assert "note" not in found


async def test_get_quantity_notes_a_quantity_the_model_has_no_recipe_for(
    deps: TurnDeps,
) -> None:
    found = await knowledge_tools.get_quantity(run_context(deps), "wind-share")

    assert found["recipe"] is None
    assert found["note"] == "alpha has no recipe for this quantity."


async def test_get_quantity_without_a_model_gives_the_quantity_only(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    found = await knowledge_tools.get_quantity(run_context(deps), "system-cost")

    assert found["recipe"] is None
    assert found["note"] == "No model is bound, so there is no recipe."


async def test_get_quantity_unknown_id_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No quantity 'nope'"):
        await knowledge_tools.get_quantity(run_context(deps), "nope")


# --- input figures ----------------------------------------------------------


async def test_get_input_figures_returns_the_models_files(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha" / "inputs" / "grids.yaml").write_text(
        "id: grids\ntitle: Grids\nfiles:\n"
        "  - path: resources/{run}/base.csv\n    source: grid\n"
        "    shows: The grid\n    question: Where?\n"
        "    query: {variable: s_nom}\n"
    )
    deps.knowledge = Registry.open(root).knowledge("alpha")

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


def test_card_index_lists_each_general_card_under_its_kind_in_id_order() -> None:
    text = knowledge_tools.card_index(fixture_knowledge())

    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert lines == [
        (
            "- alpha: Onshore wind expansion — How much onshore wind does the model "
            "build and where?"
        ),
        (
            "- beta: Hydrogen network build-out — How does the hydrogen network grow "
            "when pipelines are allowed? [no alpha section]"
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
    assert "alpha" in text


def test_card_index_marks_the_cards_the_model_does_not_cover(
    deps: TurnDeps, tmp_path: Path
) -> None:
    text = knowledge_tools.card_index(bind(deps, tmp_path, "beta").knowledge)

    marked = [line for line in text.splitlines() if line.endswith("[no beta section]")]
    assert [line[2:].split(":")[0] for line in marked] == [
        "electricity-load [demand]",
        "hydro [generation_conversion]",
        "dir",
        "flat",
    ]
    assert text.startswith("Card index for beta (pinned at ")


def test_card_index_without_a_model_is_the_general_tree() -> None:
    text = knowledge_tools.card_index(fixture_knowledge(None))

    ids = [line[2:].split(":")[0] for line in text.splitlines() if line[:2] == "- "]
    assert ids == [
        "alpha",
        "beta",
        "electricity-load [demand]",
        "hydro [generation_conversion]",
        "wind [generation_conversion]",
        "dir",
        "flat",
    ]
    assert text.startswith("Card index, general tree only")
    assert "[no " not in text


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
    (root / "general" / "topics" / "broken.md").write_text("---\nid: broken\n---\n")
    deps.knowledge = Registry.open(root).knowledge("alpha")

    assert knowledge_tools.index_instructions(run_context(deps)) is None
    assert "card index" in caplog.text


@pytest.mark.parametrize(
    ("name", "args"), [("get_data_quality", ("DE",)), ("get_input_figures", ())]
)
async def test_per_model_tools_error_without_a_model(
    deps: TurnDeps, name: str, args: tuple[str, ...]
) -> None:
    deps.knowledge = fixture_knowledge(None)

    with pytest.raises(ModelRetry, match="No model is bound"):
        await getattr(knowledge_tools, name)(run_context(deps), *args)


async def test_list_models_returns_the_registry_rows_and_the_default(
    deps: TurnDeps,
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")

    rows = await knowledge_tools.list_models(run_context(deps))

    entry = Registry.open(FIXTURE_TREE).models()[0]
    assert rows == [
        {**ModelSummary.from_entry(entry).model_dump(mode="json"), "default": True}
    ]
    assert rows[0]["id"] == "alpha"
    assert rows[0]["pinned_ref"] == entry.manifest.workflow.pinned_ref


async def test_list_models_is_available_without_a_model(deps: TurnDeps) -> None:
    deps.knowledge = fixture_knowledge(None)

    rows = await knowledge_tools.list_models(run_context(deps))

    assert [row["id"] for row in rows] == ["alpha"]
    assert rows[0]["default"] is False
