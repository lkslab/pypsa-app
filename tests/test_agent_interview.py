"""Line budget and drift checks for CONSULTANT/STUDY text vs the registered tools."""

import re

from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent.interview import CONSULTANT, STUDY
from agent.loop import turn_events
from agent.schemas import (
    AppConfig,
    ExecConfig,
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from agent.tools import agent

# A bare identifier, or a call on one, is a plausible tool mention. Anything
# else backticked (file names, anchors, markdown syntax) carries a dot,
# slash, space or bracket and never matches this.
_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def _backticked_tool_mentions(text: str) -> set[str]:
    return set(_TOOL_MENTION_RE.findall(text))


def _full_request() -> TurnRequest:
    """A turn with a project, exec, knowledge and the study skill all active.

    Every conditionally hidden toolset (study-scoped, exec-scoped,
    knowledge-scoped) is visible under this request, so the registered tool
    names it yields are the widest possible set.
    """
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hello",
        active_skill="study",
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
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
        ),
        knowledge=KnowledgeConfig(root="/nonexistent/knowledge"),
    )


async def _registered_tool_names() -> set[str]:
    captured: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        captured.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_full_request())]

    assert captured, "the model was never called"
    return {tool.name for tool in captured[0].function_tools}


def test_instruction_text_is_under_the_line_budget() -> None:
    total_lines = CONSULTANT.count("\n") + STUDY.count("\n")
    assert total_lines < 250


async def test_every_tool_mention_is_a_registered_tool_name() -> None:
    """A backticked tool name that drifts from tools.py breaks this test."""
    mentioned = _backticked_tool_mentions(CONSULTANT) | _backticked_tool_mentions(STUDY)
    assert mentioned, "expected at least one backticked tool mention"
    registered = await _registered_tool_names()
    assert mentioned <= registered, mentioned - registered


def test_consultant_carries_the_monitor_rule() -> None:
    """A pending/running/not-ready result means never poll, wait, or re-call
    a status tool, and never re-arm a monitor the context already lists."""
    normalized = " ".join(CONSULTANT.split())
    assert "monitor is already armed" in normalized
    assert "Never poll, wait or re-call a status tool" in normalized
    assert "never re-arm a monitor" in normalized


def test_consultant_carries_the_dispatch_rule() -> None:
    """A dispatch returns a pending result delivered later in a resume
    message. An error brief is relayed plainly, then retried narrower or set
    aside. A dispatched specialist is never polled."""
    normalized = " ".join(CONSULTANT.split())
    assert "hands work to a specialist and returns a pending result" in normalized
    assert "specialist's brief arrives later in a resume message" in normalized
    assert "retried narrower or" in normalized
    assert "Never poll for a dispatched specialist" in normalized


def test_consultant_names_the_chart_directives_and_row_container() -> None:
    """Both directive forms and the row container that lays them out side
    by side, per Task 8's Reports and charts paragraph."""
    assert '::plot{kind="' in CONSULTANT
    assert '::figure{id="' in CONSULTANT
    assert ":::row" in CONSULTANT


def test_consultant_names_the_frame_attributes() -> None:
    for attr in ("title", "subtitle", "caption", "source"):
        assert attr in CONSULTANT


def test_consultant_carries_the_no_inline_data_rule() -> None:
    normalized = " ".join(CONSULTANT.split())
    assert "never inline chart data" in normalized
    assert "table of numbers pasted in as a chart" in normalized
    assert "image embed" in normalized


def test_consultant_names_query_network_before_quoting_a_number() -> None:
    normalized = " ".join(CONSULTANT.split())
    assert "query_network" in normalized
    assert "before quoting any number" in normalized
    assert "static_<component>" in normalized
    assert "dim_snapshot" in normalized


def test_consultant_reports_report_format_and_save_report() -> None:
    normalized = " ".join(CONSULTANT.split())
    assert "never a `# ` title line" in normalized
    assert "save_report" in normalized


def test_consultant_carries_the_report_token_rule() -> None:
    """read_report before changing it, save the whole document with the
    token it returned, merge and retry on a conflict, name only to rename."""
    normalized = " ".join(CONSULTANT.split())
    assert "read_report" in normalized
    assert "updated_at" in normalized


def test_consultant_names_the_reference_directives() -> None:
    assert ':run{id="' in CONSULTANT
    assert ':network{id="' in CONSULTANT
    assert ':report{id="' in CONSULTANT
