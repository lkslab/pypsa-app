"""The observer view of what a session read beyond its files.

Document paths mirror the retrieval tool calls, resolve against the fixture
knowledge tree, and come back as YAML text; the instructions document is the
prompt text assembled the way the agent's instruction hooks assemble it.
"""

import asyncio
from pathlib import Path

import pytest
import yaml

from agent.interview import CONSULTANT, STUDY
from pypsa_app.backend.models import AgentSession
from pypsa_app.backend.services.agent.knowledge_docs import (
    KnowledgeDocumentError,
    PolicyFilters,
    session_document,
    session_tools,
)
from pypsa_app.backend.settings import settings

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture(autouse=True)
def _fixture_knowledge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "knowledge_dir", str(FIXTURE_ROOT))


def _doc(path: str, **filters: object):
    return asyncio.run(session_document(AgentSession(), path, PolicyFilters(**filters)))


def test_topic_card_renders_as_yaml_with_its_title() -> None:
    doc = _doc("pypsa-eur/topics/alpha")

    assert doc.kind == "knowledge"
    assert doc.path == "pypsa-eur/topics/alpha"
    assert doc.title == "Onshore wind expansion"
    assert doc.source == "cookbooks/pypsa-eur/topics/alpha.yaml"
    assert yaml.safe_load(doc.content)["question"].startswith("How much onshore")


def test_topic_index_lists_the_models_cards() -> None:
    doc = _doc("pypsa-eur/topics")

    rows = yaml.safe_load(doc.content)
    assert [row["id"] for row in rows][:1] == ["alpha"]
    assert doc.title == "Topics for pypsa-eur"
    assert doc.source == "cookbooks/pypsa-eur/topics"


@pytest.mark.parametrize(
    ("path", "key", "source"),
    [
        (
            "pypsa-eur/recipes/generation_conversion/wind",
            "id",
            "cookbooks/pypsa-eur/generation_conversion/wind.yaml",
        ),
        ("pypsa-eur/methods/flat", "family", "cookbooks/methods/flat.yaml"),
        ("pypsa-eur/methods/dir", "id", "cookbooks/methods/dir/spec.yaml"),
        (
            "pypsa-eur/data-quality/de",
            "scorecard",
            "cookbooks/pypsa-eur/data_quality/countries/DE.yaml",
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
        "pypsa-eur/topics/nope",
        "pypsa-eur/recipes/wrong-book/wind",
        "pypsa-eur/methods/../secret",
        "pypsa-mars/topics/alpha",
        "pypsa-eur",
        "pypsa-eur/topics/alpha/extra",
        "policy/DE",
        "policy/DE/not-a-table",
        "",
    ],
)
def test_paths_that_name_nothing_are_not_found(path: str) -> None:
    with pytest.raises(KnowledgeDocumentError):
        _doc(path)


def test_policy_coverage_replays_the_registry_verdicts() -> None:
    doc = _doc("policy/de/coverage")

    assert doc.kind == "policy"
    assert doc.path == "policy/DE/coverage"
    assert doc.source == "data/energy_brockhaus/coverage.csv"
    assert yaml.safe_load(doc.content)["targets"] == "complete"


def test_policy_table_carries_the_filters_it_was_narrowed_with() -> None:
    doc = _doc("policy/DE/targets", year=2030, technology="wind_offshore")

    body = yaml.safe_load(doc.content)
    assert doc.source == "data/energy_brockhaus/targets.csv"
    assert body["filters"] == {"year": 2030, "technology": "wind_offshore"}
    assert body["rows"]
    assert all(row["technology"] == "wind_offshore" for row in body["rows"])


def test_instructions_without_a_project_are_the_consultant_text_alone() -> None:
    doc = _doc("instructions")

    assert doc.kind == "instructions"
    assert doc.source == "src/agent/interview.py"
    assert doc.content.startswith(CONSULTANT.strip("\n"))
    assert STUDY.strip("\n") not in doc.content


def test_instructions_end_with_the_sessions_own() -> None:
    doc = asyncio.run(
        session_document(
            AgentSession(instructions="Answer in German."),
            "instructions",
            PolicyFilters(),
        )
    )

    assert doc.content.endswith("Answer in German.\n")


def test_tools_of_a_session_without_a_project_skip_the_project_bound_ones() -> None:
    names = [t.name for t in asyncio.run(session_tools(AgentSession()))]

    assert {"list_networks", "save_report", "list_topics", "query_policy"} <= set(names)
    assert {"run_shell", "read_artifact", "plot", "submit_bundle"}.isdisjoint(names)


def test_tools_index_and_one_definition_render_as_documents() -> None:
    index = _doc("tools")
    one = _doc("tools/save_report")

    assert index.kind == "tools"
    assert index.source == "src/agent/tools.py"
    rows = yaml.safe_load(index.content)
    assert {"name", "description"} == set(rows[0])
    assert "list_topics" in [row["name"] for row in rows]
    body = yaml.safe_load(one.content)
    assert body["name"] == "save_report"
    assert "properties" in body["parameters"]


@pytest.mark.parametrize("path", ["tools/plot", "tools/a/b"])
def test_tools_the_session_does_not_have_are_not_found(path: str) -> None:
    with pytest.raises(KnowledgeDocumentError):
        _doc(path)
