"""One-shot title generator, for both a session and a project. User text plus
assistant text in, a short title out, no tools and no conversation state
carried across calls. `TitleRequest.kind` picks the instruction and the
module-level `Agent` `generate_title` dispatches to: `"session"` (the
default, `title_agent`, the context tree's `title` fragment) or `"project"`
(`project_title_agent`, the `project-title` fragment).
"""

from typing import Literal

from pydantic import BaseModel
from pydantic_ai import Agent

from agent import telemetry
from agent.context import TREE
from agent.llm import build_model
from agent_contract.schemas import ModelConfig

# Chars kept from each message before it reaches the model, a hard ceiling
# so a long first exchange never blows the title prompt's budget.
TITLE_INPUT_BUDGET = 2000

# Past these the model answered the exchange instead of naming it, with
# slack over the prompts' six words.
TITLE_MAX_WORDS = 8
TITLE_MAX_CHARS = 60

_TRAILING_PUNCTUATION = ".!?…:"
_QUOTE_CHARS = "\"'\u2018\u2019\u201c\u201d`"


TitleKind = Literal["session", "project"]


class TitleRequest(BaseModel):
    model: ModelConfig
    user_text: str
    assistant_text: str
    kind: TitleKind = "session"


class TitleResponse(BaseModel):
    title: str


title_agent: Agent[None, str] = Agent(instructions=TREE.render("title"))
project_title_agent: Agent[None, str] = Agent(instructions=TREE.render("project-title"))

_AGENTS_BY_KIND: dict[TitleKind, Agent[None, str]] = {
    "session": title_agent,
    "project": project_title_agent,
}


def clean_title(raw: str) -> str:
    """Collapse whitespace, keep the first line, and strip surrounding
    quotes/backticks plus trailing sentence punctuation."""
    collapsed = " ".join(raw.split("\n", maxsplit=1)[0].split())
    stripped = collapsed.strip(_QUOTE_CHARS)
    return stripped.rstrip(_TRAILING_PUNCTUATION)


def accept_title(title: str) -> str:
    """The title, or the empty string (no write, retry later) when it is too
    long to be one."""
    if len(title) > TITLE_MAX_CHARS or len(title.split()) > TITLE_MAX_WORDS:
        return ""
    return title


async def generate_title(request: TitleRequest) -> str:
    model = build_model(request.model)
    user_text = request.user_text[:TITLE_INPUT_BUDGET]
    assistant_text = request.assistant_text[:TITLE_INPUT_BUDGET]
    prompt = (
        f"<user>\n{user_text}\n</user>\n<assistant>\n{assistant_text}\n</assistant>"
    )
    agent = _AGENTS_BY_KIND[request.kind]
    with telemetry.role_span("title"):
        result = await agent.run(prompt, model=model)
    output = result.output.strip()
    if "\n" in output:
        return ""
    return accept_title(clean_title(output))
