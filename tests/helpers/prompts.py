"""The assistant's instruction text as tests name it, read off the context tree.

The words live in `src/agent/context/` (`agents/*.md` bodies, fragments) and
reach a turn through `agent.prompt`; these are the pieces tests pin, so a
test reads the very text a request carries instead of a copy of it.
"""

from agent.context import TREE
from agent.prompt import agent_text, chat_text, study_method
from agent.schemas import Stage

# Each agent's whole static prompt: the root, its body, the switch list.
BOB_INSTRUCTIONS = agent_text(None)
CONSULTANT = agent_text("study")
PLAYGROUND_INSTRUCTIONS = agent_text("playground")

# The retrieval discipline every agent shares, the tree's root.
KNOWLEDGE_RULES = TREE.system

# The study's core, its per-stage blocks and the chat block.
STUDY_CORE = TREE.render("study-core") + "\n"
STUDY_STAGES: dict[Stage, str] = {
    "scoping": TREE.render("stage-scoping") + "\n",
    "pre-bundle": TREE.render("stage-pre-bundle") + "\n",
    "post-oracle": TREE.render("stage-post-oracle") + "\n",
}
STUDY = study_method()
CHAT = chat_text()

# Bob's landing block.
LANDING_HEADING = TREE.render("landing-heading")
STATE_OWN = TREE.render("state-own")
STATE_EMPTY = TREE.render("state-empty")


def state_study(runs: str) -> str:
    """The State line of a study's imported results."""
    return TREE.render("state-study", runs=runs)
