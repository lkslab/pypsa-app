"""The moves a session may make between the context tree's primary agents.

The agents themselves live in the tree (`agent.context.TREE`, `agents/*.md`);
this module only says which switches a user or model request may make. The
default agent, Bob, is stored as a null `active_agent`, so the table keys on
None for him. From Bob a session may enter the study or the playground; from
the playground it may enter the study or return to Bob; the study is left
only by the app's own handover (`services/agent/handover.py`), never by a
request. The app validates every switch against this table.
"""

from dataclasses import dataclass

from agent.context import TREE

DEFAULT_AGENT = TREE.default.name
STUDY_AGENT = "study"
PLAYGROUND_AGENT = "playground"

# From each stored state, the stored states a request may move a session to.
TRANSITIONS: dict[str | None, frozenset[str | None]] = {
    None: frozenset({STUDY_AGENT, PLAYGROUND_AGENT}),
    PLAYGROUND_AGENT: frozenset({STUDY_AGENT, None}),
    STUDY_AGENT: frozenset(),
}

# A stable listing order for `agent_targets`, Bob last.
_TARGET_ORDER: tuple[str | None, ...] = (STUDY_AGENT, PLAYGROUND_AGENT, None)


@dataclass(frozen=True)
class AgentOption:
    """One primary agent the user can switch a session to."""

    name: str
    description: str
    default: bool


def stored_agent(name: str) -> str | None:
    """The `active_agent` value for the primary agent `name`: None for the
    default, the name otherwise."""
    return None if name == DEFAULT_AGENT else name


def is_known_agent(name: str) -> bool:
    """Whether `name` names a primary agent in the packaged context tree."""
    return any(spec.name == name for spec in TREE.primaries())


def agent_targets(current: str | None) -> list[str | None]:
    """The stored states a session in `current` may be moved to, the current
    one excluded, in a stable order (study, playground, then Bob)."""
    allowed = TRANSITIONS.get(current, frozenset())
    return [target for target in _TARGET_ORDER if target in allowed]


def is_switch(current: str | None, target: str | None) -> bool:
    """Whether moving from `current` to `target` (both stored states) is a
    legal request. Staying put is always legal (an idempotent no-op)."""
    return target == current or target in TRANSITIONS.get(current, frozenset())


def agent_options(current: str | None = None) -> list[AgentOption]:
    """The primary agents a session in `current` may switch to, for the
    composer's slash menu."""
    options = []
    for target in agent_targets(current):
        spec = TREE.primary(target)
        options.append(
            AgentOption(
                name=spec.name, description=spec.description, default=spec.default
            )
        )
    return options
