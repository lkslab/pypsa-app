"""One-shot title generator, for both a session and a project. User text plus
assistant text in, a short title out, no tools and no conversation state
carried across calls. `TitleRequest.kind` picks the instruction and the
module-level `Agent` `generate_title` dispatches to: `"session"` (the
default, `title_agent`, the context tree's `title` fragment) or `"project"`
(`project_title_agent`, the `project-title` fragment).
"""

import asyncio
import logging
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel
from pydantic_ai import Agent

from pypsa_app.backend.agent import telemetry
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.decide import (
    DecisionRequest,
    NoulAnswer,
    NoulQuestion,
    decide,
)
from pypsa_app.backend.agent.llm import build_model
from pypsa_app.backend.schemas.turn import ModelConfig, TitlePlan, role_config
from pypsa_app.backend.services.agent.turn_sink import TitleProposed

logger = logging.getLogger(__name__)

# Retitle when the decision model's p_yes is strictly above this.
RETITLE_THRESHOLD = 0.9
# Chars of the assistant's answer appended to a drift check's state.
DRIFT_ASSISTANT_BUDGET = 1500

_DRIFT_QUESTION = "drifted"
_DRIFT_INSTRUCTIONS = (
    "Has the conversation moved off the current title, so that the title no "
    "longer describes what the user is now working on?"
)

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


async def _generate(
    roles: Mapping[str, ModelConfig],
    plan: TitlePlan,
    assistant_text: str,
    kind: TitleKind,
) -> str | None:
    title = await generate_title(
        TitleRequest(
            model=role_config(roles, "title"),
            user_text=plan.user_text,
            assistant_text=assistant_text,
            kind=kind,
        )
    )
    return title or None


async def _drifted(
    session_id: str,
    roles: Mapping[str, ModelConfig],
    plan: TitlePlan,
    assistant_text: str,
) -> bool:
    state = f"{plan.state or ''}\nassistant: {assistant_text[:DRIFT_ASSISTANT_BUDGET]}"
    response = await decide(
        DecisionRequest(
            model=role_config(roles, "decision"),
            fallback=role_config(roles, "chat"),
            state=state,
            questions={
                _DRIFT_QUESTION: NoulQuestion(
                    type="noul", instructions=_DRIFT_INSTRUCTIONS
                )
            },
            subject_id=session_id,
        )
    )
    answer = response.answers[_DRIFT_QUESTION]
    return isinstance(answer, NoulAnswer) and answer.p_yes > RETITLE_THRESHOLD


def _kept(result: str | BaseException | None, kind: str, session_id: str) -> str | None:
    """One title of a concurrent pair: its value, or None after a WARNING."""
    if result is not None and not isinstance(result, str | Exception):
        raise result
    if isinstance(result, Exception):
        logger.warning(
            "Title failed",
            extra={"session_id": session_id, "kind": kind},
            exc_info=result,
        )
        return None
    return result


async def title_turn(
    plan: TitlePlan,
    roles: Mapping[str, ModelConfig],
    assistant_text: str,
    *,
    session_id: str = "",
) -> TitleProposed | None:
    """The names a finished turn proposes as a `TitleProposed`.

    A `first` plan names the session, and the project too when asked, both at
    once; a `drift` plan names the session only when the decision model is
    confident the conversation moved off its title. None when nothing is
    proposed. Never raises: a failure is swallowed with a WARNING carrying the
    session id.
    """
    try:
        if plan.kind == "drift":
            if not await _drifted(session_id, roles, plan, assistant_text):
                return None
            session_title = await _generate(roles, plan, assistant_text, "session")
            project_name = None
        elif plan.name_project:
            results = await asyncio.gather(
                _generate(roles, plan, assistant_text, "session"),
                _generate(roles, plan, assistant_text, "project"),
                return_exceptions=True,
            )
            session_title, project_name = (
                _kept(r, kind, session_id)
                for r, kind in zip(results, ("session", "project"), strict=True)
            )
        else:
            session_title = await _generate(roles, plan, assistant_text, "session")
            project_name = None
    except Exception:
        logger.warning("Title failed", extra={"session_id": session_id}, exc_info=True)
        return None
    if session_title is None and project_name is None:
        return None
    return TitleProposed(session_title, project_name)
