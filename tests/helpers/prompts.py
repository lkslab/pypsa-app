"""The assistant's instruction text as tests name it, read off the context tree.

The words live in `src/pypsa_app/backend/agent/context/` (`SYSTEM.md`,
`agents/bob.md`, the skills' `SKILL.md` bodies, the fragments) and reach a
turn through `agent.prompt`; these are the pieces tests pin, so a test reads the very
text a request carries instead of a copy of it.
"""

from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.prompt import agent_text, chat_text, study_method
from pypsa_app.backend.schemas.turn import Stage

# Bob's whole static prompt: the root and his body.
BOB_INSTRUCTIONS = agent_text()

# The retrieval discipline, the root's last block.
KNOWLEDGE_RULES = TREE.system[TREE.system.index("You answer questions") :]

# The skills' bodies, what `load_skill` returns.
STUDY_SKILL_BODY = TREE.skill("study").body
PLAYGROUND_BODY = TREE.skill("playground").body

# The study's manner, core, per-stage blocks and the chat block.
STUDY_MANNER = TREE.render("study-manner") + "\n"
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
