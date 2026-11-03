"""Line budget and drift checks for the study's instruction text vs its tools.

The study is a skill Bob loads (`skills/study/SKILL.md`); once it is in
effect a turn carries Bob's prompt (`SYSTEM.md` and `agents/bob.md`), then
the study's `study-manner`, `study-core` and one `stage-*` fragment, and the
tools it sees are gated by the same stage. So
the budget is measured per turn, and every backticked tool mention in a
block must name a tool the model can actually call at that stage.
"""

import re
from dataclasses import replace

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.prompt import agent_text, study_text
from pypsa_app.backend.agent.tools import agent
from pypsa_app.backend.schemas.turn import (
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
    Stage,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from runner.percall.models import ExecConfig
from tests.helpers.agent import collect_events, make_turn
from tests.helpers.prompts import CHAT, STUDY, STUDY_CORE, STUDY_MANNER, STUDY_STAGES

CONSULTANT = agent_text()

STAGES: tuple[Stage, ...] = ("scoping", "pre-bundle", "post-oracle")

# A bare identifier, or a call on one, is a plausible tool mention. Anything
# else backticked (file names, anchors, markdown syntax) carries a dot,
# slash, space or bracket and never matches this.
_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def _backticked_tool_mentions(text: str) -> set[str]:
    """Backticked identifiers but the skills' own names (`study`)."""
    return set(_TOOL_MENTION_RE.findall(text)) - TREE.skill_names


def _full_request(stage: Stage) -> TurnInput:
    """A turn with a project, exec and knowledge all active, at `stage`.

    Every conditionally hidden toolset (project-scoped, exec-scoped,
    knowledge-scoped, stage-scoped) is visible under one of these requests,
    so their union is the widest possible set of registered names.
    """
    return make_turn(
        prompt="hello",
        skills=["study"],
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage=stage,
        ),
        knowledge=KnowledgeConfig(root="/nonexistent/knowledge"),
    )


def _chat_request() -> TurnInput:
    """A turn without exec: the plain chat session's toolset. (Every turn
    carries its project now, so the project-less session is gone.)"""
    return replace(_full_request("scoping"), exec=None)


async def _tool_names_of(request: TurnInput) -> set[str]:
    captured: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        captured.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

    assert captured, "the model was never called"
    return {tool.name for tool in captured[0].function_tools}


async def _registered_tool_names(stage: Stage) -> set[str]:
    return await _tool_names_of(_full_request(stage))


def test_the_full_method_is_the_core_and_every_stage_block() -> None:
    assert STUDY_CORE in STUDY
    for block in STUDY_STAGES.values():
        assert block in STUDY


@pytest.mark.parametrize("stage", STAGES)
def test_a_turns_instruction_text_is_under_the_line_budget(stage: Stage) -> None:
    # Bob's prompt plus the study's blocks: one agent, so a study turn carries
    # both (it read 139 lines as its own agent before the study became a
    # skill; 200 at scoping since; the Project report and charts paragraph in
    # SYSTEM.md added 34 lines to every turn).
    per_turn = agent_text().count("\n") + study_text(stage).count("\n")
    assert per_turn < 250


def test_scoping_dispatches_once_and_narrows_a_follow_up() -> None:
    """The brief stands for the stage: a sectors change never re-dispatches,
    a named carrier goes back only after carriers_needed, as a follow-up."""
    block = STUDY_STAGES["scoping"]

    assert "dispatch `scope_question` once" in block
    assert "narrowing sectors never\n   re-dispatches" in block
    assert "only then does a named technology" in block
    assert "follow_up" in block


@pytest.mark.parametrize("stage", STAGES)
def test_each_stage_block_names_its_stage(stage: Stage) -> None:
    assert STUDY_STAGES[stage].startswith(f"Stage: {stage}.")


@pytest.mark.parametrize("stage", STAGES)
def test_the_interview_carries_no_report_contract(stage: Stage) -> None:
    """The consultant settles specs.yaml; the Project report is kept through
    its tools."""
    text = STUDY_CORE + STUDY_STAGES[stage]
    for phrase in (
        "Problem Statement",
        "Modelling Ansatz",
        "Policy Context",
        "z:",
        "anchor",
        "refs:",
        "Embed",
    ):
        assert phrase not in text, (stage, phrase)
    assert "report.md" not in STUDY_STAGES[stage]
    assert "compile_report" not in STUDY_CORE
    assert "`edit_report`" in STUDY_CORE


def test_the_consultant_carries_no_coverage_verdict() -> None:
    """Every topic can be modelled; the text speaks of limitations, not verdicts."""
    text = CONSULTANT + STUDY
    for phrase in ("coverage", "can_scope", "coverage verdict"):
        assert phrase not in text, phrase
    assert "limitations" in CONSULTANT


def test_the_consultant_answers_with_cases_and_the_model_it_has() -> None:
    """The industry-3 lessons: sectors are asked, never inferred from the
    question's subject; a supply question gets a case, not arithmetic; a
    mechanism the cards lack is said so, with the nearest solved number."""
    scoping = STUDY_STAGES["scoping"]
    assert "Asked, never inferred" in scoping
    assert "the topic's own, one card each" in scoping
    # Cards go up in batches, and the policy lookup precedes the policy card.
    assert "five cards in a turn" in scoping
    assert "scenarios\nand policy" in scoping
    assert "dispatch `research_policy` with the question" in scoping
    assert "Research none" not in scoping
    assert "Policy is settled too" in STUDY_STAGES["pre-bundle"]
    assert "policy conversation" not in STUDY_STAGES["pre-bundle"]
    assert "never by\n   arithmetic" in scoping
    assert "the model has none" in STUDY_MANNER
    assert "never promise an extension" in STUDY_MANNER
    assert "never computed by hand" in CONSULTANT
    assert "writes nothing" in STUDY_STAGES["post-oracle"]
    assert "never as a repair" in STUDY_STAGES["post-oracle"]
    assert "dry run of the staged" in STUDY_STAGES["pre-bundle"]
    assert "no hook adds" in STUDY_STAGES["pre-bundle"]


async def test_the_chat_block_names_no_tool_and_runs_nothing() -> None:
    """A session without a project runs nothing and names no tool in its block."""
    mentioned = _backticked_tool_mentions(CHAT)
    assert mentioned == set()
    assert "nothing runs" in CHAT
    assert "edit_report" in await _tool_names_of(_chat_request())
    assert "edit_report" in await _registered_tool_names("scoping")


async def test_every_tool_mention_is_a_registered_tool_name() -> None:
    """A backticked tool name that drifts from tools.py breaks this test."""
    mentioned = _backticked_tool_mentions(CONSULTANT) | _backticked_tool_mentions(STUDY)
    assert mentioned, "expected at least one backticked tool mention"
    registered: set[str] = set()
    for stage in STAGES:
        registered |= await _registered_tool_names(stage)
    # SYSTEM.md also names the playground's figure tools.
    registered |= await _tool_names_of(
        replace(_full_request("scoping"), skills=("playground",))
    )
    assert mentioned <= registered, mentioned - registered


@pytest.mark.parametrize("stage", STAGES)
async def test_each_stage_block_mentions_only_tools_visible_at_that_stage(
    stage: Stage,
) -> None:
    """The block a turn reads must not name a tool that turn cannot call."""
    # The study's own blocks; Bob's text names his analyst at every stage.
    mentioned = _backticked_tool_mentions(STUDY_CORE) | _backticked_tool_mentions(
        STUDY_STAGES[stage]
    )
    visible = await _registered_tool_names(stage)
    assert mentioned <= visible, mentioned - visible


def test_consultant_names_the_reference_directives() -> None:
    assert ':run{id="' in CONSULTANT
    assert ':network{id="' in CONSULTANT
    assert ':report{id="' in CONSULTANT
