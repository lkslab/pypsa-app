"""The study-type registry: the landing tiles a chat can be opened from.

A tile names a knowledge topic (its id is the topic card's slug) or one of
the two non-topic intents, bringing a network of the user's own and the
PyPSA playground. The frontend hardcodes the same nine for their icons;
the backend validates a session's
`study_type` here at creation through `agent.contract`; and both agents
render `study_type_text` into the prompt so the tile the user picked reaches
the model as context. It is context only: it neither activates the study
skill nor settles a specs key; the playground tile is the one exception,
the app opens the session with the playground skill already active
(`agent.skills`).

Static on purpose: the topic ids mirror the shipped cards, but nothing here
reads the knowledge root (unit tests run against a fixture tree without
these topics).
"""

from dataclasses import dataclass

from pydantic_ai import RunContext

from agent.deps import TurnDeps


@dataclass(frozen=True)
class StudyType:
    id: str
    title: str
    # The topic card slug the tile stands for, None for the import tile.
    topic: str | None
    # One sentence on what the user is after, read by the agent.
    brief: str


IMPORT_NETWORK = "import-network"
PLAYGROUND = "playground"

STUDY_TYPES: dict[str, StudyType] = {
    t.id: t
    for t in (
        StudyType(
            id="capacity-expansion",
            title="Capacity expansion",
            topic="capacity-expansion",
            brief=(
                "what generation, storage and grid mix meets demand at least "
                "cost under policy constraints"
            ),
        ),
        StudyType(
            id="transmission-planning",
            title="Transmission planning",
            topic="transmission-planning",
            brief=(
                "where and when to build transmission, what congestion or "
                "non-building costs, which corridors are robust"
            ),
        ),
        StudyType(
            id="storage-dispatch",
            title="Storage dispatch",
            topic="storage-dispatch",
            brief=(
                "how much storage the system needs, of what duration and "
                "where, how it dispatches and what it earns"
            ),
        ),
        StudyType(
            id="clean-procurement",
            title="Clean procurement",
            topic="clean-procurement",
            brief=(
                "how a large consumer procures clean electricity, what each "
                "matching rule costs and what it builds"
            ),
        ),
        StudyType(
            id="locational-electricity-markets",
            title="Locational electricity markets",
            topic="locational-electricity-markets",
            brief=(
                "whether to price by node, zone or nation, and what the "
                "current zone map costs and for whom"
            ),
        ),
        StudyType(
            id="marginal-price-prediction",
            title="Marginal price prediction",
            topic="marginal-price-prediction",
            brief=(
                "the shape and statistics of marginal prices over the day, "
                "the year and across nodes"
            ),
        ),
        StudyType(
            id="asset-cost-benefit",
            title="Asset cost-benefit",
            topic="asset-cost-benefit",
            brief=(
                "whether one interconnector, plant or storage project is worth "
                "building and who captures the benefit"
            ),
        ),
        StudyType(
            id=IMPORT_NETWORK,
            title="Import own network",
            topic=None,
            brief="bringing a PyPSA network of their own into the project",
        ),
        StudyType(
            id=PLAYGROUND,
            title="PyPSA playground",
            topic=None,
            brief=(
                "understanding how something in an energy system model works, "
                "or trying a small what-if on a toy model, before or instead "
                "of a full study"
            ),
        ),
    )
}


def is_known_study_type(name: str) -> bool:
    """Whether `name` names a registered tile."""
    return name in STUDY_TYPES


def study_type_text(name: str | None) -> str:
    """The prompt block for the tile the chat was opened from, empty when
    none was picked (or the id is unknown: the app validated it at creation).

    Pure, so the Context tab renders the same words.
    """
    study_type = STUDY_TYPES.get(name) if name else None
    if study_type is None:
        return ""
    head = (
        f"The user opened this chat from the '{study_type.title}' tile: "
        f"they are after {study_type.brief}."
    )
    if study_type.id == PLAYGROUND:
        return (
            f"{head} The session opened in the playground; a later event "
            "beginning 'Playground closed' says what they covered there.\n"
        )
    if study_type.topic is None:
        return (
            f"{head} Point them to the Import network button (the Networks "
            "heading in the sidebar, or the project overview) and, once the "
            "network appears in the project, offer the basic network plots.\n"
        )
    return (
        f"{head} When you scope, pass topic_id='{study_type.topic}' to "
        "`scope_question` so the scoper starts from that card; the tile "
        "settles topic_card.\n"
    )


def study_type_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The tile block, registered on both agents."""
    return study_type_text(ctx.deps.study_type)
