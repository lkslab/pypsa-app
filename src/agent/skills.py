"""The skill registry, what is available beyond the always-on floor, and the
moves a session may make between skills.

A skill bundles a name, a one-line description for the floor instructions,
and the full instruction text that loads only while it is active. The text
itself stays in `interview.py` and `playground_text.py`, this module only
indexes it. Keeping the registry here rather than in `interview.py` avoids
a circular import, since `interview.py`'s `study_instructions` checks
`deps.active_skill` directly instead of importing `study_active` from here
at module level.

`TRANSITIONS` is the state machine over `active_skill`: from no skill a
session may enter the study or the playground; from the playground it may
enter the study or return to no skill; the study is left only by the app's
own handover (`services/agent/handover.py`), never by a user or model
request. The app validates every transition against this table.
"""

from dataclasses import dataclass

from agent.deps import TurnDeps
from agent.interview import STUDY
from agent.playground_text import PLAYGROUND


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    instructions: str


STUDY_SKILL = "study"
PLAYGROUND_SKILL = "playground"

SKILLS: dict[str, Skill] = {
    STUDY_SKILL: Skill(
        name=STUDY_SKILL,
        description=(
            "study: a structured interview that scopes an energy question "
            "into a runnable PyPSA study, ending in a submitted run; once the "
            "run passes, its networks are imported and the main agent takes "
            "over. The user activates it with /study."
        ),
        instructions=STUDY,
    ),
    PLAYGROUND_SKILL: Skill(
        name=PLAYGROUND_SKILL,
        description=(
            "playground: concepts explained on small runnable PyPSA toy "
            "models, with their charts, numbers and code, for learning or a "
            "back-of-the-envelope case rather than the project's own "
            "networks. The user activates it with /playground and leaves it "
            "with /study or /analyse."
        ),
        instructions=PLAYGROUND,
    ),
}

# From each state, the states a user or model request may move a session to.
# None is the skill-less main mode. The study has no exits here on purpose.
TRANSITIONS: dict[str | None, frozenset[str | None]] = {
    None: frozenset({STUDY_SKILL, PLAYGROUND_SKILL}),
    PLAYGROUND_SKILL: frozenset({STUDY_SKILL, None}),
    STUDY_SKILL: frozenset(),
}

# A stable listing order for `skill_targets`, None last.
_TARGET_ORDER: tuple[str | None, ...] = (STUDY_SKILL, PLAYGROUND_SKILL, None)


def skill_descriptions() -> str:
    """One line per registered skill, for the always-on instruction floor."""
    return "\n".join(f"- {skill.description}" for skill in SKILLS.values())


def is_known_skill(name: str) -> bool:
    """Whether `name` names a registered skill."""
    return name in SKILLS


def skill_targets(current: str | None) -> list[str | None]:
    """The skills a session in `current` may be moved to, the current one
    excluded, in a stable order (study, playground, then none)."""
    allowed = TRANSITIONS.get(current, frozenset())
    return [target for target in _TARGET_ORDER if target in allowed]


def is_transition(current: str | None, target: str | None) -> bool:
    """Whether moving from `current` to `target` is a legal request.

    Staying put is always legal (an idempotent no-op for the caller).
    """
    return target == current or target in TRANSITIONS.get(current, frozenset())


def study_active(deps: TurnDeps) -> bool:
    """Whether the turn has the study skill active."""
    return deps.active_skill == STUDY_SKILL


def playground_active(deps: TurnDeps) -> bool:
    """Whether the turn has the playground skill active."""
    return deps.active_skill == PLAYGROUND_SKILL
