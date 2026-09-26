"""The playground's handover: the note a session leaves for its next agent
when it moves out of the playground.

A session in the playground (`active_skill == "playground"`, see
`agent.skills`) may move to the study or back to the main mode, by a slash
command or by the model's `activate_skill` once the user confirmed. Either
way `transition_skill` (`services/agent/session.py`) appends one `event`
message built here, so the consultant's or Bob's first turn reads what the
user already covered as history instead of re-explaining it. The model's
own summary (concepts, toy models, a suggested topic) is used when it gave
one; a slash-command exit has none, so the toy models are recovered from
the session's stored tool calls and their concepts from the toy index,
and the topic is suggested from the concept-to-topic map below.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent.contract import STUDY_SKILL
from agent.knowledge import KnowledgeError, toymodel_index
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pypsa_app.backend.models import AgentSession

logger = logging.getLogger(__name__)

# The toy tools whose `slug` argument names a model the user looked at.
_TOY_CALLS = frozenset({"open_toy_model", "show_toy_figure", "read_toy_code"})

# Concept tags of the toy index (`toymodels/index.yaml`, `concepts_vocabulary`)
# mapped to the topic card a study on that concept would scope from. First
# match by frequency wins; tags absent here suggest nothing.
CONCEPT_TOPICS: dict[str, str] = {
    **dict.fromkeys(
        (
            "capacity-expansion",
            "investment",
            "co2-cap",
            "shadow-price",
            "screening-curve",
            "lcoe",
            "pathway",
            "myopic-foresight",
            "perfect-foresight",
            "multi-investment-periods",
            "sector-coupling",
            "net-zero",
            "carbon-management",
            "stochastic-programming",
            "cvar",
            "weather-year",
            "mga",
        ),
        "capacity-expansion",
    ),
    **dict.fromkeys(
        (
            "nodal-pricing",
            "lmp",
            "lopf",
            "congestion",
            "redispatch",
            "zonal-market",
            "market-design",
            "flow-based-market-coupling",
            "market-coupling",
            "spatial-clustering",
            "sclopf",
        ),
        "locational-electricity-markets",
    ),
    **dict.fromkeys(
        (
            "storage",
            "battery",
            "arbitrage",
            "cycles",
            "water-value",
            "hydro",
            "reservoir",
            "rolling-horizon",
            "electric-vehicles",
            "smart-charging",
            "thermal-storage",
        ),
        "storage-dispatch",
    ),
    **dict.fromkeys(
        ("transmission-expansion", "transmission", "line-rating", "ntc"),
        "transmission-planning",
    ),
    **dict.fromkeys(
        (
            "merit-order",
            "marginal-price",
            "dispatch",
            "price-duration-curve",
            "scarcity-pricing",
            "price-spread",
            "unit-commitment",
            "demand-elasticity",
            "imperfect-competition",
        ),
        "marginal-price-prediction",
    ),
    **dict.fromkeys(("cfd", "ppa", "capture-rate", "subsidy"), "clean-procurement"),
    **dict.fromkeys(
        ("cost-benefit", "interconnector", "cost-recovery", "market-value", "revenue"),
        "asset-cost-benefit",
    ),
}


@dataclass(frozen=True)
class PlaygroundSummary:
    """What the playground covered, as the model reported it on leaving."""

    concepts: tuple[str, ...] = ()
    toy_models: tuple[str, ...] = ()
    suggested_topic: str | None = None


def explored_toy_models(session: AgentSession) -> list[str]:
    """The toy model ids the session's stored tool calls opened, first seen first."""
    seen: dict[str, None] = {}
    for message in session.messages:
        parts = message.parts.get("parts") if isinstance(message.parts, dict) else None
        for part in parts or []:
            if not isinstance(part, dict) or part.get("type") != "tool-call":
                continue
            if part.get("name") not in _TOY_CALLS:
                continue
            args = part.get("args")
            slug = args.get("slug") if isinstance(args, dict) else None
            if isinstance(slug, str) and slug:
                seen.setdefault(slug, None)
    return list(seen)


def _index_concepts(toy_models: list[str]) -> list[str]:
    """The concept tags of the given toy models, from the index, in index order."""
    if not toy_models:
        return []
    try:
        rows = toymodel_index(settings.knowledge_path)
    except KnowledgeError:
        return []
    wanted = set(toy_models)
    tags: dict[str, None] = {}
    for row in rows:
        if row.get("id") in wanted:
            for tag in row.get("concepts") or []:
                tags.setdefault(str(tag), None)
    return list(tags)


def suggest_topic(concepts: list[str]) -> str | None:
    """The topic card the most frequent mapped concept points at, or None."""
    counts: dict[str, int] = {}
    for tag in concepts:
        topic = CONCEPT_TOPICS.get(tag.strip().lower())
        if topic:
            counts[topic] = counts.get(topic, 0) + 1
    if not counts:
        return None
    # max keeps the first of equally frequent topics, in mapping order.
    return max(counts, key=lambda topic: counts[topic])


def handover_note(
    session: AgentSession, target: str | None, summary: PlaygroundSummary | None
) -> str:
    """The event text appended when the session leaves the playground for `target`."""
    given = summary or PlaygroundSummary()
    toy_models = list(given.toy_models) or explored_toy_models(session)
    concepts = list(given.concepts) or _index_concepts(toy_models)
    what = ", ".join(concepts) if concepts else "PyPSA basics"
    where = ", ".join(toy_models) if toy_models else "none opened"
    head = f"Playground closed: the user explored {what} on toy models ({where})."
    if target == STUDY_SKILL:
        topic = given.suggested_topic or suggest_topic(concepts)
        hint = (
            f" Suggested topic for scope_question: topic_id='{topic}'."
            if topic
            else " No topic suggested; scope from their question."
        )
        return (
            f"{head} They now want to model their own case.{hint} "
            "Build on what they already understand; do not re-explain it."
        )
    return (
        f"{head} This session is now handled by the main agent; the user wants "
        "to work on the project's own networks. Refer back to the toy models by "
        "name when they help."
    )
