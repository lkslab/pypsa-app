"""The observer view of what a session read beyond its files.

Document paths mirror the retrieval tool calls, resolve against the fixture
knowledge tree, and come back as YAML text; the instructions document is the
prompt text assembled the way the agent's instruction hooks assemble it.
"""

import asyncio
from pathlib import Path

import pytest
import yaml

from agent.results_analyst import RESULTS_INSTRUCTIONS
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.models import AgentSession
from pypsa_app.backend.services.agent.knowledge_docs import (
    KnowledgeDocumentError,
    PolicyFilters,
    session_document,
    session_subagents,
    session_tools,
)
from tests.helpers.prompts import (
    BOB_INSTRUCTIONS,
    CHAT,
    CONSULTANT,
    PLAYGROUND_INSTRUCTIONS,
    STUDY,
    STUDY_CORE,
    STUDY_STAGES,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture(autouse=True)
def _fixture_knowledge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", FIXTURE_ROOT)


def _doc(path: str, **filters: object):
    """A document of a study session without a project; outside the study a
    session's instructions and tools are Bob's."""
    session = AgentSession(active_agent="study")
    return asyncio.run(session_document(None, session, path, PolicyFilters(**filters)))


def test_topic_card_renders_as_yaml_with_its_title() -> None:
    doc = _doc("topics/alpha")

    assert doc.kind == "knowledge"
    assert doc.path == "topics/alpha"
    assert doc.title == "Onshore wind expansion"
    assert doc.source == "topics/alpha.yaml"
    assert yaml.safe_load(doc.content)["question"].startswith("How much onshore")


def test_topic_index_lists_every_card_with_its_models() -> None:
    doc = _doc("topics")

    rows = yaml.safe_load(doc.content)
    assert [row["id"] for row in rows] == ["alpha", "beta"]
    assert rows[0]["models"] == ["pypsa-eur"]
    assert doc.title == "Topics"
    assert doc.source == "topics"


def test_the_carriers_shelf_lists_every_card_with_its_book() -> None:
    doc = _doc("carriers")

    rows = yaml.safe_load(doc.content)
    assert [(row["book"], row["id"]) for row in rows] == [
        ("demand", "load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]
    assert doc.title == "Carriers"
    assert doc.source == "carriers"


@pytest.mark.parametrize(
    ("path", "key", "source"),
    [
        (
            "carriers/generation_conversion/wind",
            "id",
            "carriers/generation_conversion/wind.yaml",
        ),
        ("carriers/wind", "id", "carriers/generation_conversion/wind.yaml"),
        ("carriers/demand/load", "id", "carriers/demand/load.yaml"),
        # The pre-rename shelf: stored sessions replay their calls as this path.
        (
            "recipes/generation_conversion/wind",
            "id",
            "carriers/generation_conversion/wind.yaml",
        ),
        ("methods/flat", "family", "methods/flat.yaml"),
        ("methods/dir", "id", "methods/dir/spec.yaml"),
        (
            "data-quality/pypsa-eur/de",
            "families",
            "data_quality/pypsa-eur/countries/DE.yaml",
        ),
        (
            "toymodels/merit-order-dispatch",
            "results",
            "toymodels/merit-order-dispatch/card.yaml",
        ),
        (
            "toymodels/storage-arbitrage",
            "knobs",
            "toymodels/storage-arbitrage/card.yaml",
        ),
    ],
)
def test_the_other_shelves_resolve_and_name_their_file(
    path: str, key: str, source: str
) -> None:
    doc = _doc(path)

    assert key in yaml.safe_load(doc.content)
    assert doc.source == source


@pytest.mark.parametrize(
    "path",
    [
        "topics/nope",
        "carriers/wrong-book/wind",
        "recipes/wrong-book/wind",
        "carriers/nope",
        "carriers/generation_conversion/load",
        "methods/../secret",
        "data-quality/pypsa-mars/de",
        "data-quality/de",
        "pypsa-eur",
        "pypsa-eur/topics/alpha",
        "topics/alpha/extra",
        "policy/DE",
        "policy/DE/not-a-table",
        "toymodels/nope",
        "toymodels/../topics/alpha",
        "toymodels/merit-order-dispatch/card.yaml",
        "toymodels/nope/model.py",
        "",
    ],
)
def test_paths_that_name_nothing_are_not_found(path: str) -> None:
    with pytest.raises(KnowledgeDocumentError):
        _doc(path)


def test_the_toymodels_shelf_lists_the_index_and_serves_the_code() -> None:
    index = _doc("toymodels")
    rows = yaml.safe_load(index.content)
    assert [row["id"] for row in rows] == ["merit-order-dispatch", "storage-arbitrage"]
    assert index.source == "toymodels/index.yaml"

    code = _doc("toymodels/merit-order-dispatch/model.py")
    assert code.content.startswith('"""merit-order-dispatch fixture')
    assert code.title.endswith("(code)")
    assert code.source == "toymodels/merit-order-dispatch/model.py"


def test_policy_coverage_replays_the_registry_verdicts() -> None:
    doc = _doc("policy/de/coverage")

    assert doc.kind == "policy"
    assert doc.path == "policy/DE/coverage"
    assert doc.source == "policy/coverage.csv"
    assert yaml.safe_load(doc.content)["targets"] == "complete"


def test_policy_table_carries_the_filters_it_was_narrowed_with() -> None:
    doc = _doc("policy/DE/targets", year=2030, technology="wind_offshore")

    body = yaml.safe_load(doc.content)
    assert doc.source == "policy/targets.csv"
    assert body["filters"] == {"year": 2030, "technology": "wind_offshore"}
    assert body["rows"]
    assert all(row["technology"] == "wind_offshore" for row in body["rows"])


def test_instructions_without_a_project_are_the_consultant_and_chat_text() -> None:
    doc = _doc("instructions")

    assert doc.kind == "instructions"
    assert doc.source == "src/agent/context/agents/study.md"
    assert doc.content.startswith(CONSULTANT.strip("\n"))
    assert CHAT.strip("\n") in doc.content
    assert STUDY.strip("\n") not in doc.content


def test_instructions_outside_the_study_are_bobs() -> None:
    """A session with no active skill, or one whose study ended, is Bob's."""
    doc = asyncio.run(
        session_document(
            None,
            AgentSession(instructions="Answer in German."),
            "instructions",
            PolicyFilters(),
        )
    )

    assert doc.kind == "instructions"
    assert doc.source == "src/agent/context/agents/bob.md"
    assert doc.content.startswith(BOB_INSTRUCTIONS.strip("\n"))
    assert doc.content.endswith("Answer in German.\n")
    assert CONSULTANT.strip("\n") not in doc.content
    assert CHAT.strip("\n") not in doc.content


def test_instructions_in_the_playground_are_the_playground_agents() -> None:
    """The playground branch: its text, then the toy index, then the tile
    and the session's own text."""
    doc = asyncio.run(
        session_document(
            None,
            AgentSession(
                active_agent="playground",
                study_type="playground",
                instructions="Answer in German.",
            ),
            "instructions",
            PolicyFilters(),
        )
    )

    assert doc.kind == "instructions"
    assert doc.source == "src/agent/context/agents/playground.md"
    assert doc.content.startswith(PLAYGROUND_INSTRUCTIONS.strip("\n"))
    index = doc.content.index("Toy models (toymodels directory: ")
    assert "- merit-order-dispatch:" in doc.content
    assert index < doc.content.index("'PyPSA playground' tile")
    assert doc.content.endswith("Answer in German.\n")
    assert BOB_INSTRUCTIONS.strip("\n") not in doc.content


def test_tools_in_the_playground_are_the_toy_tools_and_the_floor() -> None:
    names = {
        t.name
        for t in asyncio.run(
            session_tools(None, AgentSession(active_agent="playground"))
        )
    }

    assert names == {
        "list_networks",
        "activate_agent",
        "list_toy_models",
        "open_toy_model",
        "read_toy_code",
    }


def test_tools_outside_the_study_are_bobs() -> None:
    names = {t.name for t in asyncio.run(session_tools(None, AgentSession()))}

    # No project in this session; knowledge is always set, so the scoper's
    # dispatches show beside the floor.
    assert names == {
        "list_networks",
        "activate_agent",
        "scope_question",
        "research_policy",
    }


def test_instructions_end_with_the_sessions_own() -> None:
    doc = asyncio.run(
        session_document(
            None,
            AgentSession(instructions="Answer in German."),
            "instructions",
            PolicyFilters(),
        )
    )

    assert doc.content.endswith("Answer in German.\n")


def test_instructions_carry_the_tile_before_the_sessions_own() -> None:
    """The Context tab renders the tile block where the agents' hooks put it,
    right before the session's own text, on Bob and on the consultant."""
    for active_agent in (None, "study"):
        doc = asyncio.run(
            session_document(
                None,
                AgentSession(
                    active_agent=active_agent,
                    study_type="marginal-price-prediction",
                    instructions="Answer in German.",
                ),
                "instructions",
                PolicyFilters(),
            )
        )

        tile = doc.content.index("'Marginal price prediction' tile")
        assert tile < doc.content.index("Answer in German.")
        assert doc.content.endswith("Answer in German.\n")


def test_instructions_without_a_tile_carry_no_tile_block() -> None:
    doc = asyncio.run(
        session_document(None, AgentSession(), "instructions", PolicyFilters())
    )

    assert "tile" not in doc.content


def test_tools_of_a_session_without_a_project_skip_the_project_bound_ones() -> None:
    session = AgentSession(active_agent="study")
    names = [t.name for t in asyncio.run(session_tools(None, session))]

    assert {"list_networks", "scope_question", "research_policy"} <= set(names)
    assert {
        "run_shell",
        "read_artifact",
        "plot",
        "submit_bundle",
        "add_finding",
    }.isdisjoint(names)


def test_tools_index_and_one_definition_render_as_documents() -> None:
    index = _doc("tools")
    one = _doc("tools/scope_question")

    assert index.kind == "tools"
    assert index.source == "src/agent/tools.py"
    rows = yaml.safe_load(index.content)
    assert {"name", "description"} == set(rows[0])
    assert "scope_question" in [row["name"] for row in rows]
    body = yaml.safe_load(one.content)
    assert body["name"] == "scope_question"
    assert "properties" in body["parameters"]


@pytest.mark.parametrize("path", ["tools/plot", "tools/a/b"])
def test_tools_the_session_does_not_have_are_not_found(path: str) -> None:
    with pytest.raises(KnowledgeDocumentError):
        _doc(path)


def test_subagents_index_names_each_with_its_tools() -> None:
    doc = _doc("subagents")

    assert doc.kind == "tools"
    assert doc.source == "src/agent/nested_agents.py"
    rows = yaml.safe_load(doc.content)
    assert [row["name"] for row in rows] == [
        "scoper",
        "policy_researcher",
        "diagnostician",
        "results_analyst",
        "network_analyst",
        "runner",
        "assumptions_planner",
    ]
    assert rows[3] == {
        "name": "results_analyst",
        "tools": [
            "get_scenarios",
            "run_python",
            "write_file",
            "draw_figure",
            "attach_figure",
        ],
    }
    assert "get_topic_card" in rows[0]["tools"]
    assert "list_carriers" in rows[0]["tools"]


def test_a_subagents_instructions_are_its_own_text() -> None:
    doc = _doc("subagents/results_analyst/instructions")

    assert doc.kind == "instructions"
    assert doc.path == "subagents/results_analyst/instructions"
    assert doc.title == "results_analyst instructions"
    assert doc.source == "src/agent/context/agents/results_analyst.md"
    assert doc.content == RESULTS_INSTRUCTIONS.strip("\n") + "\n"


def test_a_subagents_tools_index_and_one_definition_render_as_documents() -> None:
    index = _doc("subagents/results_analyst/tools")
    one = _doc("subagents/results_analyst/tools/attach_figure")

    assert index.kind == "tools"
    assert index.source == "src/agent/results_analyst.py"
    assert [row["name"] for row in yaml.safe_load(index.content)] == [
        "get_scenarios",
        "run_python",
        "write_file",
        "draw_figure",
        "attach_figure",
    ]
    assert one.path == "subagents/results_analyst/tools/attach_figure"
    body = yaml.safe_load(one.content)
    assert body["name"] == "attach_figure"
    assert "figure_id" in body["parameters"]["properties"]


@pytest.mark.parametrize(
    "path",
    [
        "subagents/nope",
        "subagents/nope/tools",
        "subagents/plotter",
        "subagents/results_analyst/knowledge",
        "subagents/results_analyst/instructions/extra",
        "subagents/results_analyst/tools/plot",
        "subagents/results_analyst/tools/a/b",
    ],
)
def test_subagent_paths_that_name_nothing_are_not_found(path: str) -> None:
    with pytest.raises(KnowledgeDocumentError):
        _doc(path)


def test_session_subagents_list_the_analyst_with_its_tools() -> None:
    summaries = asyncio.run(session_subagents(None, AgentSession()))

    assert [s.name for s in summaries] == [
        "scoper",
        "policy_researcher",
        "diagnostician",
        "results_analyst",
        "network_analyst",
        "runner",
        "assumptions_planner",
    ]
    assert summaries[3].source == "src/agent/context/agents/results_analyst.md"
    assert [t.name for t in summaries[3].tools] == [
        "get_scenarios",
        "run_python",
        "write_file",
        "draw_figure",
        "attach_figure",
    ]


def test_instructions_of_a_project_session_follow_its_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The observer reads the block the turn at that stage reads, no other."""
    from pypsa_app.backend.models import Project

    project = Project(name="p", path=str(tmp_path))
    session = AgentSession(project=project, active_agent="study")

    doc = asyncio.run(
        session_document(
            None, session, "instructions", PolicyFilters(), stage="pre-bundle"
        )
    )

    assert STUDY_CORE.strip("\n") in doc.content
    assert CHAT.strip("\n") not in doc.content
    assert STUDY_STAGES["pre-bundle"].strip("\n") in doc.content
    assert STUDY_STAGES["scoping"].strip("\n") not in doc.content
    assert STUDY_STAGES["post-oracle"].strip("\n") not in doc.content


def test_tools_of_a_project_session_follow_its_stage(tmp_path: Path) -> None:
    from pypsa_app.backend.models import Project

    project = Project(name="p", path=str(tmp_path))
    session = AgentSession(project=project, active_agent="study")

    scoping = {t.name for t in asyncio.run(session_tools(None, session, "scoping"))}
    pre_bundle = {
        t.name for t in asyncio.run(session_tools(None, session, "pre-bundle"))
    }
    post_oracle = {
        t.name for t in asyncio.run(session_tools(None, session, "post-oracle"))
    }

    assert "analyse_results" not in scoping
    assert {"read_artifact", "scope_question", "add_finding"} <= scoping
    assert "submit_bundle" in pre_bundle
    assert "analyse_results" not in pre_bundle
    assert {"submit_bundle", "analyse_results"} <= post_oracle
