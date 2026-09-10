"""Line budget and drift checks for the instruction text vs the registered tools.

The method is stage-scoped: a turn carries CONSULTANT, STUDY_CORE and one
STUDY_STAGES block, and the tools it sees are gated by the same stage. So
the budget is measured per turn, and every backticked tool mention in a
block must name a tool the model can actually call at that stage.
"""

import re

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent.interview import CONSULTANT, STUDY, STUDY_CORE, STUDY_STAGES
from agent.loop import turn_events
from agent.schemas import (
    AppConfig,
    ExecConfig,
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
    Stage,
    TurnRequest,
)
from agent.tools import agent

STAGES: tuple[Stage, ...] = ("scoping", "pre-bundle", "post-oracle")

# A bare identifier, or a call on one, is a plausible tool mention. Anything
# else backticked (file names, anchors, markdown syntax) carries a dot,
# slash, space or bracket and never matches this.
_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def _backticked_tool_mentions(text: str) -> set[str]:
    return set(_TOOL_MENTION_RE.findall(text))


def _full_request(stage: Stage) -> TurnRequest:
    """A turn with a project, exec and knowledge all active, at `stage`.

    Every conditionally hidden toolset (project-scoped, exec-scoped,
    knowledge-scoped, stage-scoped) is visible under one of these requests,
    so their union is the widest possible set of registered names.
    """
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        prompt="hello",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
        ),
        project=ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage=stage,
        ),
        knowledge=KnowledgeConfig(root="/nonexistent/knowledge", token=None),
    )


async def _registered_tool_names(stage: Stage) -> set[str]:
    captured: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        captured.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_full_request(stage))]

    assert captured, "the model was never called"
    return {tool.name for tool in captured[0].function_tools}


def test_the_full_method_is_the_core_and_every_stage_block() -> None:
    assert STUDY.startswith(STUDY_CORE)
    for block in STUDY_STAGES.values():
        assert block in STUDY


@pytest.mark.parametrize("stage", STAGES)
def test_a_turns_instruction_text_is_under_the_line_budget(stage: Stage) -> None:
    per_turn = (
        CONSULTANT.count("\n")
        + STUDY_CORE.count("\n")
        + STUDY_STAGES[stage].count("\n")
    )
    assert per_turn < 120


@pytest.mark.parametrize("stage", STAGES)
def test_each_stage_block_names_its_stage(stage: Stage) -> None:
    assert STUDY_STAGES[stage].startswith(f"Stage: {stage}.")


async def test_every_tool_mention_is_a_registered_tool_name() -> None:
    """A backticked tool name that drifts from tools.py breaks this test."""
    mentioned = _backticked_tool_mentions(CONSULTANT) | _backticked_tool_mentions(STUDY)
    assert mentioned, "expected at least one backticked tool mention"
    registered: set[str] = set()
    for stage in STAGES:
        registered |= await _registered_tool_names(stage)
    assert mentioned <= registered, mentioned - registered


@pytest.mark.parametrize("stage", STAGES)
async def test_each_stage_block_mentions_only_tools_visible_at_that_stage(
    stage: Stage,
) -> None:
    """The block a turn reads must not name a tool that turn cannot call."""
    mentioned = (
        _backticked_tool_mentions(CONSULTANT)
        | _backticked_tool_mentions(STUDY_CORE)
        | _backticked_tool_mentions(STUDY_STAGES[stage])
    )
    visible = await _registered_tool_names(stage)
    assert mentioned <= visible, mentioned - visible
