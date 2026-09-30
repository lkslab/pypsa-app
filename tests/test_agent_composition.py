"""Instructions composed from the context tree, and the one `_visible` gate.

There is one agent, Bob: every request's instructions are
`agent.prompt.compose` over the turn's deps and messages so far, his root and
body and then the blocks the turn's state and its skills in effect call for;
every toolset shows only for Bob's own config or a skill in effect. The
wording pins and budgets live in `test_agent_bob.py`,
`test_agent_study_text.py` and the toy-model tests; this file checks the
frame they compose into, and that a skill loaded mid-turn widens the very
next request.
"""

from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent import tools
from agent.context import LOAD_TOOL_NAME, TOOLSET_NAMES, TREE
from agent.deps import TurnDeps
from agent.prompt import agent_text, instruction_blocks
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from agent.skillset import active_skills, loaded_in
from agent.subagents import REGISTRY, toolset_tool_names
from tests.helpers.agent import backticked_tool_mentions, tool_names

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


def _project(stage: str = "scoping") -> ProjectDirInfo:
    return ProjectDirInfo.model_validate(
        {
            "project_id": PROJECT_ID,
            "workflow_url": "http://repo",
            "workdir": f"/nonexistent/projects/{PROJECT_ID}",
            "stage": stage,
            "workflow_status": "ready",
        }
    )


def _deps(http: httpx.AsyncClient, *skills: str, **fields: object) -> TurnDeps:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        skills=frozenset(skills),
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT)),
    )
    for name, value in fields.items():
        setattr(deps, name, value)
    return deps


def _widest(http: httpx.AsyncClient, stage: str, *skills: str) -> TurnDeps:
    return _deps(
        http,
        *skills,
        project=_project(stage),
        exec_config=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
    )


def test_the_prompt_is_the_root_then_bobs_body() -> None:
    text = agent_text()
    assert text.startswith(TREE.system)
    assert text.endswith(TREE.default.body)


def test_the_skill_blocks_follow_the_skills_in_effect(
    http: httpx.AsyncClient,
) -> None:
    landing = TREE.render("landing-heading")
    stage = TREE.render("stage-scoping")
    toys = "Toy models (toymodels directory:"

    def text(*skills: str) -> str:
        return "\n".join(instruction_blocks(_deps(http, *skills, project=_project())))

    assert landing in text()
    assert stage not in text()
    assert toys not in text()
    assert stage in text("study")
    assert toys in text("playground")
    assert landing in text("study", "playground")


def test_a_study_without_a_project_reads_the_chat_block(
    http: httpx.AsyncClient,
) -> None:
    text = "\n".join(instruction_blocks(_deps(http, "study")))
    assert TREE.render("chat") in text
    assert TREE.render("study-core") not in text


def test_a_load_in_the_replayed_history_is_the_backends_to_count() -> None:
    """Loads past `history_len` are this run's; earlier ones the backend has
    already weighed (a study it closed stays closed)."""
    load = ModelResponse(
        parts=[ToolCallPart(tool_name=LOAD_TOOL_NAME, args={"id": "study"})]
    )
    messages: list[ModelMessage] = [ModelRequest.user_text_prompt("hi"), load]
    assert loaded_in(messages) == {"study"}
    deps = TurnDeps(app_base_url="x", turn_token="t", http=httpx.AsyncClient())
    deps.history_len = 2
    assert active_skills(deps, messages) == frozenset()
    deps.history_len = 1
    assert active_skills(deps, messages) == {"study"}


async def test_a_skill_loaded_mid_turn_widens_the_next_request(
    http: httpx.AsyncClient,
) -> None:
    seen: list[tuple[str, set[str]]] = []

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(
            (str(messages[-1].instructions), {t.name for t in info.function_tools})
        )
        if len(seen) == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name=LOAD_TOOL_NAME, args={"id": "study"})]
            )
        return ModelResponse(parts=[TextPart("ok")])

    deps = _deps(http, project=_project())
    await tools.agent.run("build my case", deps=deps, model=FunctionModel(model))

    (before, tools_before), (after, tools_after) = seen
    assert TREE.render("study-core") not in before
    assert TREE.render("study-core") in after
    assert "read_artifact" not in tools_before
    assert "read_artifact" in tools_after


async def test_the_halt_notice_closes_the_blocks(http: httpx.AsyncClient) -> None:
    deps = _deps(http, project=_project(), instructions="Be brief.")
    deps.halt = "a run is in flight"

    blocks = instruction_blocks(deps)

    assert blocks[-1] == TREE.render("halt", reason="a run is in flight")


def test_every_toolset_bob_or_a_skill_names_is_known() -> None:
    names = set(TREE.default.tools)
    for skill in TREE.skills:
        names |= set(skill.tools)
    assert names <= TOOLSET_NAMES
    assert set(tools.TOOLSETS) == TOOLSET_NAMES


async def test_a_toolset_shows_only_while_bob_or_a_skill_names_it(
    http: httpx.AsyncClient,
) -> None:
    plain = await tool_names(_widest(http, "post-oracle"))
    study = await tool_names(_widest(http, "post-oracle", "study"))
    playground = await tool_names(_widest(http, "post-oracle", "playground"))

    assert "plot_network" in plain & study & playground
    assert "submit_bundle" not in plain | playground
    assert "submit_bundle" in study
    assert "open_toy_model" in playground
    assert "open_toy_model" not in plain | study
    # Bob's analyst-only view yields to the full run tools once the study is on.
    assert "diagnose_run" not in plain
    assert {"diagnose_run", "analyse_results"} <= study


@pytest.mark.parametrize("skills", [(), ("study",)])
async def test_every_tool_mention_is_a_tool_the_turn_can_call(
    http: httpx.AsyncClient, skills: tuple[str, ...]
) -> None:
    """A backticked tool name in Bob's prompt that drifts from his toolsets
    breaks this test (the study's stage blocks are checked per stage in
    `test_agent_study_text.py`, the playground's body in the toy tests)."""
    mentioned = backticked_tool_mentions(agent_text())
    visible: set[str] = set()
    for stage in ("scoping", "pre-bundle", "post-oracle"):
        visible |= await tool_names(_widest(http, stage, *skills))
    assert mentioned <= visible, mentioned - visible


def test_every_subagent_tool_mention_is_in_its_own_toolset() -> None:
    """A subagent body naming a primary tool it does not hold is a prompt bug."""
    primary = set().union(*(toolset_tool_names(t) for t in tools.TOOLSETS.values()))
    for config in TREE.subagents():
        toolsets = REGISTRY[config.name].agent.toolsets
        held = set().union(*(toolset_tool_names(t) for t in toolsets))
        named = backticked_tool_mentions(config.body) & (primary | held)
        assert named & held, config.name
        assert named <= held, (config.name, named - held)
