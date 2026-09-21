"""The skill registry, what is available beyond the always-on floor.

A skill bundles a name, a one-line description for the floor instructions,
and the full instruction text that loads only while it is active. The text
itself stays in `interview.py`, this module only indexes it. Keeping the
registry here rather than in `interview.py` avoids a circular import,
since `interview.py`'s `study_instructions` checks `deps.active_skill`
directly instead of importing `study_active` from here at module level.
"""

from dataclasses import dataclass

from agent.deps import TurnDeps
from agent.interview import STUDY


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    instructions: str


STUDY_SKILL = "study"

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
}


def skill_descriptions() -> str:
    """One line per registered skill, for the always-on instruction floor."""
    return "\n".join(f"- {skill.description}" for skill in SKILLS.values())


def is_known_skill(name: str) -> bool:
    """Whether `name` names a registered skill."""
    return name in SKILLS


def study_active(deps: TurnDeps) -> bool:
    """Whether the turn has the study skill active."""
    return deps.active_skill == STUDY_SKILL
