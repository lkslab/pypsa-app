"""The rendered system message: golden snapshot, budget, structure, drift, order."""

import os
import re
from pathlib import Path

import pytest

from pypsa_app.backend.agent import instructions
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    BackendInfo,
    MonitorContext,
    ProjectDirInfo,
)
from tests.support.agent import (
    backticked_tool_mentions,
    bare_deps,
    instructions_text,
    local_exec,
    run_context,
    tool_names,
)
from tests.support.knowledge import fixture_knowledge, fixture_policy

TESTS = Path(__file__).parents[2]
SNAPSHOT = TESTS / "fixtures" / "context" / "rendered-maximal.md"
AGENT_PACKAGE = TESTS.parent / "src" / "pypsa_app" / "backend" / "agent"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

_RENDER_CALL = re.compile(r"""TREE\.render\(\s*["']([\w-]+)["']""")


def maximal_deps(**fields: object) -> TurnDeps:
    """Every family on, a study open from a topic tile, every per-turn block present."""
    config = {
        "project": ProjectDirInfo(
            project_id=PROJECT_ID,
            workflow_url="http://repo",
            model_id="pypsa-eur",
            workdir="/projects/maximal",
            stage="pre-bundle",
            specs_block=(
                "- question (text, due scoping): settled: 2030 heat\n"
                "- topic_card (text, required before bundle): settled: heat-pumps -- "
                "The user picked the Heat pumps topic on the new-chat screen."
            ),
        ),
        "exec": local_exec(),
        "knowledge": fixture_knowledge(),
        "policy": fixture_policy(),
        "local_mode": True,
        "skills": {"study"},
        "backends": [
            BackendInfo(name="local", type="local", default=True),
            BackendInfo(name="zecm", type="slurm-ssh", default=False),
        ],
        "monitors": MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="run",
                    subject_id="run-1",
                    name="base.yaml",
                    started_at="2026-10-29T10:00:00",
                    deadline=None,
                )
            ],
            notes=["monitor mon-0 on run run-0 was cleared"],
        ),
        "view_line": (
            "On screen: focused report Scenario notes (scenario-notes); "
            "also open: report Costs (costs), network results/base.nc."
        ),
        "halt": None,
    }
    config.update(fields)
    return bare_deps(**config)


async def test_rendered_prompt_matches_the_snapshot() -> None:
    # the file ends in one newline, which the end-of-file hook insists on
    text = await instructions_text(maximal_deps()) + "\n"
    if os.environ.get("UPDATE_SNAPSHOT") == "1":
        SNAPSHOT.write_text(text)
        return
    assert text == SNAPSHOT.read_text(), (
        "the rendered prompt changed; review the diff and rerun with "
        "UPDATE_SNAPSHOT=1 to rewrite tests/fixtures/context/rendered-maximal.md"
    )


async def test_charts_text_no_longer_forbids_presentation() -> None:
    text = await instructions_text(maximal_deps())
    assert "never colours, axes or" not in text
    assert "no x, y, colour or stacked option" not in text
    assert "Style. style sets presentation" in text


async def test_rendered_prompt_stays_under_the_line_budget() -> None:
    text = await instructions_text(maximal_deps())
    assert len(text.splitlines()) < 530


def test_every_fragment_is_rendered_exactly_once_in_the_package() -> None:
    found: list[str] = []
    for path in sorted(AGENT_PACKAGE.rglob("*.py")):
        found += _RENDER_CALL.findall(path.read_text())
    unknown = set(found) - TREE.fragment_names
    assert not unknown
    for name in sorted(TREE.fragment_names):
        assert found.count(name) == 1, name


_FAMILY_DEPS = {
    "exec": lambda: bare_deps(exec=local_exec()),
    "subagents": lambda: bare_deps(exec=local_exec()),
    "knowledge": lambda: bare_deps(knowledge=fixture_knowledge()),
    "policy": lambda: bare_deps(policy=fixture_policy()),
    "study": lambda: bare_deps(skills={"study"}),
    "backends": lambda: bare_deps(local_mode=True),
}


# charts names `get_input_figures` only when the knowledge tools are shown.
_HEDGED = {"charts": {"get_input_figures"}}


@pytest.mark.parametrize("family", FAMILIES, ids=lambda f: f.toolset.id)
async def test_family_text_names_only_tools_its_turn_offers(family) -> None:
    family_id = family.toolset.id
    deps = _FAMILY_DEPS.get(family_id, bare_deps)()
    mentioned = backticked_tool_mentions(TREE.family(family_id)) - _HEDGED.get(
        family_id, set()
    )
    assert mentioned <= await tool_names(deps), family_id


async def test_primary_names_only_always_on_tools() -> None:
    """Skill names are backticked in primary but are not tools."""
    mentioned = backticked_tool_mentions(TREE.primary) - TREE.skill_names
    assert mentioned <= await tool_names(bare_deps())


def test_off_texts_name_no_tool() -> None:
    for family in FAMILIES:
        family_id = family.toolset.id
        off = TREE.family_off(family_id)
        if off is not None:
            assert not backticked_tool_mentions(off), family_id


async def test_halt_line_comes_last() -> None:
    text = await instructions_text(maximal_deps(halt="x"))
    without = await instructions_text(maximal_deps())
    assert text.startswith(without)
    tail = text[len(without) :].strip()
    assert tail
    assert "\n\n" not in tail
    assert "x" in tail


async def test_card_index_absent_without_a_knowledge_handle() -> None:
    assert "Card index for" not in await instructions_text(bare_deps())


async def test_card_index_sits_between_the_family_texts_and_the_skills() -> None:
    text = await instructions_text(
        bare_deps(knowledge=fixture_knowledge(), skills={"study"})
    )

    index = text.index("Card index for alpha")
    assert text.index(TREE.family("knowledge")) < index
    assert "- alpha: Onshore wind expansion" in text[index:]
    assert index < text.index(TREE.skill("study").body.rstrip("\n"))


async def test_model_fragments_follow_the_index_in_file_name_order() -> None:
    text = await instructions_text(
        bare_deps(knowledge=fixture_knowledge(), skills={"study"})
    )

    first = text.index("Alpha reads its cutouts")
    second = text.index("Alpha solves with highs")
    assert text.index("Card index for alpha") < first < second
    assert second < text.index(TREE.skill("study").body.rstrip("\n"))


async def test_model_fragments_absent_without_a_handle() -> None:
    assert "Alpha reads its cutouts" not in await instructions_text(bare_deps())


def test_model_context_instructions_is_none_without_a_fragment() -> None:
    deps = bare_deps(knowledge=fixture_knowledge(model=None))
    assert instructions.model_context_instructions(run_context(deps)) is None
