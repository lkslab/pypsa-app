"""The study-type registry: the landing tiles a chat can be opened from.

A tile names a knowledge topic (its id is the topic card's slug) or one of
the two non-topic intents, bringing a network of the user's own and the
PyPSA playground. The frontend hardcodes the same sixteen for their icons;
the backend validates a session's
`study_type` here at creation (`is_known_study_type`); and every
prompt carries `study_type_text` (`agent.prompt`) so the tile the user picked
reaches the model as context. It is context only: it neither opens the study
nor settles a specs key; the playground tile is the one exception: the
session it opens is created with the playground skill recorded, so it is in
effect from the first turn, and its tile line has the model load its method.

Static on purpose: the topic ids mirror the shipped cards, but nothing here
reads the knowledge root (unit tests run against a fixture tree without
these topics).
"""

from dataclasses import dataclass

from pypsa_app.backend.agent.context import TREE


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
            id="hydrogen-grid",
            title="Hydrogen grid",
            topic="hydrogen-grid",
            brief=(
                "where a hydrogen backbone pays off, which gas pipelines to "
                "repurpose, how much storage, and when to import instead"
            ),
        ),
        StudyType(
            id="municipal-heat",
            title="Municipal heat",
            topic="municipal-heat",
            brief=(
                "whether a city or region expands district heating or goes "
                "building by building with heat pumps, on which heat sources"
            ),
        ),
        StudyType(
            id="industrial-decarbonisation",
            title="Industrial decarbonisation",
            topic="industrial-decarbonisation",
            brief=(
                "how a region's industry gets off fossil fuels, what hydrogen "
                "and electricity that needs and where, what remains to capture"
            ),
        ),
        StudyType(
            id="e-fuels",
            title="E-fuels",
            topic="e-fuels",
            brief=(
                "what synthetic fuels for ships and aircraft cost, how much "
                "synthesis that takes and where, and when imports beat making them"
            ),
        ),
        StudyType(
            id="carbon-management",
            title="Carbon management",
            topic="carbon-management",
            brief=(
                "how much capture and removal a target needs, which of CCS, "
                "DAC and BECCS the system buys, and where the CO2 goes"
            ),
        ),
        StudyType(
            id="transport-electrification",
            title="Transport electrification",
            topic="transport-electrification",
            brief=(
                "what an EV uptake path does to the power system, what smart "
                "charging and V2G are worth, electric or hydrogen trucks"
            ),
        ),
        StudyType(
            id="security-of-supply",
            title="Security of supply",
            topic="security-of-supply",
            brief=(
                "whether the plan keeps the lights on through a bad weather "
                "year or a lost fleet, corridor or import, and what a shortfall costs"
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

    Pure, so the Context tab renders the same words; the sentences are the
    context tree's `tile-*` fragments.
    """
    study_type = STUDY_TYPES.get(name) if name else None
    if study_type is None:
        return ""
    head = TREE.render("tile-head", title=study_type.title, brief=study_type.brief)
    if study_type.id == PLAYGROUND:
        tail = TREE.render("tile-playground")
    elif study_type.topic is None:
        tail = TREE.render("tile-import")
    else:
        tail = TREE.render("tile-topic", topic=study_type.topic)
    return f"{head} {tail}\n"
