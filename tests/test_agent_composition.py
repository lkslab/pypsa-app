"""Instructions composed from the context tree, and the one `_visible` gate.

Every request's instructions are `agent.prompt.compose` over the turn's deps:
the active agent's root and body with the switch list, then the blocks its
state calls for. Every toolset shows only for an agent whose `agents/*.md`
config names it. The wording pins and budgets per agent live in
`test_agent_bob.py`, `test_agent_study_text.py` and the playground tests;
this file checks the frame they compose into.
"""

from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent import tools
from agent.context import TOOLSET_NAMES, TREE
from agent.deps import TurnDeps
from agent.prompt import agent_text, instruction_blocks, switch_options
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from tests.helpers.agent import backticked_tool_mentions, tool_names

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
PRIMARIES = ("bob", "study", "playground")


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


def _deps(http: httpx.AsyncClient, agent: str | None, **fields: object) -> TurnDeps:
    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
    deps.active_agent = None if agent == "bob" else agent
    for name, value in fields.items():
        setattr(deps, name, value)
    return deps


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


def _widest(http: httpx.AsyncClient, agent: str, stage: str) -> TurnDeps:
    return _deps(
        http,
        agent,
        project=_project(stage),
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT)),
        exec_config=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
    )


async def _request_instructions(deps: TurnDeps) -> str:
    seen: dict[str, object] = {}

    def capture(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen["instructions"] = messages[-1].instructions
        return ModelResponse(parts=[TextPart("ok")])

    await tools.agent.run("hi", deps=deps, model=FunctionModel(capture))
    return str(seen["instructions"])


@pytest.mark.parametrize("agent", PRIMARIES)
def test_an_agents_prompt_is_the_root_its_body_then_the_switch_list(
    agent: str,
) -> None:
    spec = TREE.primary(None if agent == "bob" else agent)
    text = agent_text(spec.name if agent != "bob" else None)

    assert text.startswith(TREE.system)
    assert text.index(spec.body) > 0
    assert text.endswith(switch_options())


def test_the_switch_list_names_the_agents_a_session_starts_without() -> None:
    lines = switch_options().splitlines()
    assert lines[0] == "Agents the user can switch to:"
    assert [line.split(":")[0] for line in lines[1:]] == ["- playground", "- study"]


async def test_the_request_carries_the_composed_blocks(
    http: httpx.AsyncClient,
) -> None:
    deps = _deps(http, "study", project=_project(), instructions="Be brief.")

    text = await _request_instructions(deps)

    assert text == "\n\n".join(b.strip("\n") for b in instruction_blocks(deps))
    assert text.endswith("Be brief.")


async def test_the_halt_notice_closes_the_request(http: httpx.AsyncClient) -> None:
    deps = _deps(http, "bob", project=_project(), instructions="Be brief.")
    deps.halt = "a run is in flight"

    text = await _request_instructions(deps)

    assert text.endswith(TREE.render("halt", reason="a run is in flight"))


def test_each_agent_reads_only_its_own_state_blocks(http: httpx.AsyncClient) -> None:
    """The landing is Bob's, the stage block the study's, the toy index the
    playground's."""
    landing = TREE.render("landing-heading")
    stage = TREE.render("stage-scoping")
    blocks = {
        agent: "\n".join(
            instruction_blocks(
                _deps(
                    http,
                    agent,
                    project=_project(),
                    knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT)),
                )
            )
        )
        for agent in PRIMARIES
    }

    assert landing in blocks["bob"]
    assert stage in blocks["study"]
    assert "Toy models (toymodels directory:" in blocks["playground"]
    assert landing not in blocks["study"] + blocks["playground"]
    assert stage not in blocks["bob"] + blocks["playground"]
    assert "Toy models (" not in blocks["bob"] + blocks["study"]


def test_a_study_without_a_project_reads_the_chat_block(
    http: httpx.AsyncClient,
) -> None:
    text = "\n".join(instruction_blocks(_deps(http, "study")))
    assert TREE.render("chat") in text
    assert TREE.render("study-core") not in text


def test_every_primary_lists_known_toolsets() -> None:
    for spec in TREE.primaries():
        assert set(spec.tools) <= TOOLSET_NAMES, spec.name
    assert set(tools.TOOLSETS) == TOOLSET_NAMES


async def test_a_toolset_shows_only_for_an_agent_that_lists_it(
    http: httpx.AsyncClient,
) -> None:
    study = await tool_names(_widest(http, "study", "pre-bundle"))
    bob = await tool_names(_widest(http, "bob", "pre-bundle"))
    playground = await tool_names(_widest(http, "playground", "pre-bundle"))

    assert "submit_bundle" in study
    assert "submit_bundle" not in bob | playground
    assert "open_toy_model" in playground
    assert "open_toy_model" not in bob | study
    assert "plot_network" in bob
    assert "plot_network" not in study | playground


# The playground's text also names its toy library's chart builders, and
# the shared root names `scope_question`, a dispatch it does not carry; its
# own mentions are pinned in `test_agent_toymodel_tools.py`.
@pytest.mark.parametrize("agent", ["bob", "study"])
async def test_every_tool_mention_is_a_tool_the_agent_can_call(
    http: httpx.AsyncClient, agent: str
) -> None:
    """A backticked tool name in an agent's prompt that drifts from its
    toolsets breaks this test (the study's stage blocks are checked per
    stage in `test_agent_study_text.py`)."""
    mentioned = backticked_tool_mentions(agent_text(None if agent == "bob" else agent))
    visible: set[str] = set()
    for stage in ("scoping", "pre-bundle", "post-oracle"):
        visible |= await tool_names(_widest(http, agent, stage))
    assert mentioned <= visible, mentioned - visible
