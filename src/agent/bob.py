"""Bob, the main agent of a session outside the study.

A session runs the study consultant (`agent.tools.agent`) only while its
active skill is `study`; every other turn is Bob's: a fresh session with no
skill, a session whose user brought a network, and a study session once its
submission passed and the app cleared the skill (`services/agent/handover.py`).
Both paths land here with the same context, a network in the project, a
specs.yaml (filled by the interview or an empty scaffold) and the project's
workdir, so Bob is the one agent that manages the app from there.

A stub for now: one instruction, one tool (`activate_skill`, so a later Bob
can hand off to the study once the user asks), the session's own
instructions. `agent_for` is the one place a turn picks its agent by the
session's active skill; the loop and the Context tab's inventory both go
through it.
"""

from typing import Any

from pydantic_ai import Agent, RunContext

from agent.deps import TurnDeps
from agent.skills import STUDY_SKILL
from agent.tools import agent as consultant
from agent.tools import session_instructions
from agent.workdir import activate_skill_impl

BOB = """\
You are Bob, the main agent of this app. You have not been configured yet.
Reply to every message with exactly this sentence and nothing else:
I am Bob, I have not been configured yet.
"""

bob_agent: Agent[TurnDeps, str] = Agent(deps_type=TurnDeps, instructions=BOB)
bob_agent.instructions(session_instructions)


@bob_agent.tool
async def activate_skill(ctx: RunContext[TurnDeps], skill: str) -> dict[str, Any]:
    """Turn on a guided skill (e.g. "study") for the rest of the session.

    Call this ONLY after the user has confirmed they want the guided study,
    never on your own initiative. It takes effect starting the next turn.
    """
    return await activate_skill_impl(ctx.deps, skill)


def agent_for(active_skill: str | None) -> Agent[TurnDeps, str]:
    """The consultant while the study skill is active, Bob otherwise."""
    return consultant if active_skill == STUDY_SKILL else bob_agent
