"""The assumptions planner: a nested agent that decides what the sign-off
chart shows for this study.

The consultant's `show_assumptions` draws the techno-economic sign-off chart
from the workflow's cost data. Which rows it shows, how they are grouped and
how their efficiencies read is a plan. The app computes a default plan from
the config and the tracker's sectors; this agent refines it from the study
framing: the tracker, the topic card and the carrier cards the tracker
names, against the catalogue of rows the cost data actually holds. It
returns typed data, never a chart; the app validates the plan against the
tables and the template draws it, so a plan can only ever change content.

Runs through `subagent.run_nested` on the outer turn's model and usage,
without tools: everything it needs is in the dispatch prompt, so the plan
costs one request. Any failure (no model, a refused catalogue, a planner
that gives up) leaves the tool drawing the default plan.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry

from agent.artifact_tools import (
    TRACKER_HEADING,
    render_tracker,
    settled_keys,
    tracker_text,
)
from agent.knowledge import (
    KnowledgeError,
    Model,
    load_carrier,
    load_topic,
    model_section,
)
from agent.knowledge_tools import DEFAULT_MODEL, knowledge_root
from agent.subagent import run_nested
from agent.workdir import fetch_assumptions_catalogue, show_assumptions_impl

if TYPE_CHECKING:
    from pydantic_ai.usage import RunUsage

    from agent.deps import TurnDeps

log = logging.getLogger(__name__)

PLANNER_INSTRUCTIONS = """\
You decide what the techno-economic sign-off chart shows for one study and
return a typed plan. You never talk to the user and never draw; the app
draws your plan from the workflow's cost data and the consultant shows it.

The chart is shown at scoping, before anything runs: the investment, storage,
fuel cost and efficiency assumptions the run will use, one column per
technology, grouped into sector blocks. The prompt holds the study framing
settled so far, the topic card and the carrier cards the framing names, the
default plan the app would draw on its own, and the catalogue of every row
the cost data holds. Work from those; there is nothing else to read.

Refine the default plan, do not rebuild it. Keep the power-sector rows unless
the question and the sectors say the study is not about power at all. Add
the rows the topic and carrier cards say the study hinges on: a card's
"known in pypsa-eur as" names usually match a catalogue id. Drop a default
row only when the study plainly does not turn on it. Use catalogue ids only,
spelled exactly; never invent a row. Ordinarily at most ten technologies,
twelve at most. Group by sector with a plain label each, power first; a
row's efficiency reads as `cop` for a heat pump and `round_trip` for a
storage, else `efficiency`; name a side product only where the catalogue's
side products column lists it for that row.

plain_summary is one to three sentences for a lay reader saying what the
chart adds or leaves out against the app's default and why, naming
technologies in words, never ids. rationale is one line per change. Return
PlanFailure only when the catalogue is empty or the framing cannot be read.
"""

# One request answers; the second absorbs an output-validation retry.
PLANNER_REQUEST_LIMIT = 2
_CARRIERS_MAX = 8
_COVERS_MAX_CHARS = 800
_APPROACH_MAX_CHARS = 600
_WHEN_MAX_CHARS = 400

EfficiencyKind = Literal["efficiency", "cop", "round_trip"]


class PlanGroup(BaseModel):
    """One sector block: its label and its rows, in the order drawn."""

    label: str
    technologies: list[str]


class AssumptionsPlan(BaseModel):
    """What the chart shows; the app validates it against the cost data."""

    technologies: list[str]
    groups: list[PlanGroup] = Field(default_factory=list)
    efficiency_kinds: dict[str, EfficiencyKind] = Field(default_factory=dict)
    side_products: dict[str, list[str]] = Field(default_factory=dict)
    plain_summary: str
    # Why each change against the default; for the consultant, not the app.
    rationale: str = ""


class PlanFailure(BaseModel):
    """The plan could not be made; the app draws its default."""

    error: str


@dataclass
class PlannerDeps:
    turn: TurnDeps
    horizons: list[int]
    # The rows the cost data holds, as the app's catalogue lists them.
    catalogue: list[dict[str, Any]]
    # The plan the app draws without a planner.
    default_plan: dict[str, Any]
    # The settled tracker keys rendered for the prompt; None without a
    # project (a chat session) or when the back-channel read failed.
    tracker: str | None = None
    topic: dict[str, Any] | None = None
    carriers: list[dict[str, Any]] = field(default_factory=list)


planner_agent: Agent[PlannerDeps, AssumptionsPlan | PlanFailure] = Agent(
    deps_type=PlannerDeps,
    output_type=(AssumptionsPlan, PlanFailure),
    instructions=PLANNER_INSTRUCTIONS,
)


# ── the prompt ────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else " ".join(str(v) for v in value or [])
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def trim_topic(card: dict[str, Any], model: Model) -> dict[str, Any]:
    """A topic card's id, title, when to use it and its approach for the model."""
    try:
        approach = model_section(card, model).get("approach", "")
    except KnowledgeError:
        approach = ""
    return {
        "id": str(card.get("id", "")),
        "title": str(card.get("title", "")),
        "when_to_use": _clip(card.get("when_to_use", ""), _WHEN_MAX_CHARS),
        "approach": _clip(approach, _APPROACH_MAX_CHARS),
    }


def trim_carrier(card: dict[str, Any], model: Model) -> dict[str, Any]:
    """A carrier card's id, title, summary, when to use it and what the model
    covers out of the box, the last two capped."""
    covers = ""
    try:
        section = model_section(card, model)
    except KnowledgeError:
        section = {}
    out_of_box = section.get("out_of_box")
    if isinstance(out_of_box, dict):
        covers = str(out_of_box.get("covers", ""))
    return {
        "id": str(card.get("id", "")),
        "title": str(card.get("title", "")),
        "summary": _clip(card.get("summary", ""), _COVERS_MAX_CHARS),
        "when_to_use": _clip(card.get("when_to_use", ""), _WHEN_MAX_CHARS),
        "covers": _clip(covers, _COVERS_MAX_CHARS),
    }


def _render_card(card: dict[str, Any]) -> str:
    lines = [f"- id: {card['id']}"]
    lines.extend(
        f"  {key}: {value}" for key, value in card.items() if key != "id" and value
    )
    return "\n".join(lines)


def render_catalogue(rows: list[dict[str, Any]]) -> str:
    """One line per row: id, unit, what the data provides, side products, source."""
    lines = []
    for row in rows:
        provides = ", ".join(row.get("provides") or []) or "-"
        products = ", ".join(row.get("side_products") or []) or "-"
        lines.append(
            f"- {row['id']} | {row.get('investment_unit') or '-'} | "
            f"provides: {provides} | side products: {products} | "
            f"{row.get('source') or '-'}"
        )
    return "\n".join(lines) or "(empty)"


def render_plan(plan: dict[str, Any]) -> str:
    groups = "; ".join(
        f"{g.get('label')}: {', '.join(g.get('technologies') or [])}"
        for g in plan.get("groups") or []
    )
    kinds = ", ".join(
        f"{t}: {k}" for t, k in (plan.get("efficiency_kinds") or {}).items()
    )
    products = ", ".join(
        f"{t}: {', '.join(p)}" for t, p in (plan.get("side_products") or {}).items()
    )
    return "\n".join(
        [
            f"technologies: {', '.join(plan.get('technologies') or []) or '-'}",
            f"groups: {groups or '-'}",
            f"efficiency kinds: {kinds or '-'}",
            f"side products: {products or '-'}",
        ]
    )


def _dispatch_prompt(deps: PlannerDeps) -> str:
    lines = [f"Horizons: {', '.join(str(h) for h in deps.horizons) or '-'}", ""]
    lines.append(TRACKER_HEADING)
    lines.append(
        deps.tracker
        if deps.tracker is not None
        else "no tracker (no project in this session); refine from the catalogue alone"
    )
    lines.append("")
    lines.append("Topic card:")
    lines.append(_render_card(deps.topic) if deps.topic else "none named yet")
    lines.append("")
    lines.append("Carrier cards:")
    lines.append(
        "\n".join(_render_card(c) for c in deps.carriers)
        if deps.carriers
        else "none named yet"
    )
    lines.append("")
    lines.append("Default plan:")
    lines.append(render_plan(deps.default_plan))
    lines.append("")
    count = len(deps.catalogue)
    lines.append(f"Catalogue ({count} rows the cost data holds; use these ids only):")
    lines.append(render_catalogue(deps.catalogue))
    return "\n".join(lines)


def _study_cards(
    deps: TurnDeps, keys: dict[str, Any]
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The topic and carrier cards the tracker names, trimmed; a card that
    cannot be read is skipped."""
    if deps.knowledge is None:
        return None, []
    root = knowledge_root(deps)
    model_key = keys.get("model")
    model: Model = (
        model_key if model_key in ("pypsa-eur", "pypsa-earth") else DEFAULT_MODEL
    )
    topic = None
    topic_id = keys.get("topic_card")
    if isinstance(topic_id, str) and topic_id:
        try:
            topic = trim_topic(load_topic(root, topic_id), model)
        except KnowledgeError as e:
            log.warning("assumptions planner: topic card %r skipped: %s", topic_id, e)
    carriers: list[dict[str, Any]] = []
    named = keys.get("carriers")
    for slug in (named if isinstance(named, list) else [])[:_CARRIERS_MAX]:
        try:
            carriers.append(trim_carrier(load_carrier(root, str(slug)), model))
        except KnowledgeError as e:
            log.warning("assumptions planner: carrier card %r skipped: %s", slug, e)
    return topic, carriers


# ── the dispatch ──────────────────────────────────────────────────────────


async def run_assumptions_planner(
    deps: TurnDeps,
    *,
    horizons: list[int],
    catalogue: list[dict[str, Any]],
    default_plan: dict[str, Any],
    usage: RunUsage,
    parent_id: str | None = None,
) -> AssumptionsPlan | PlanFailure:
    """Plan the chart for this study, or say why not.

    The tracker and the cards it names are read here, before the model
    runs; the planner itself has no tools.
    """
    text = await tracker_text(deps, reader="assumptions planner")
    keys = settled_keys(text) if text is not None else {}
    topic, carriers = _study_cards(deps, keys)
    planner_deps = PlannerDeps(
        turn=deps,
        horizons=horizons,
        catalogue=catalogue,
        default_plan=default_plan,
        tracker=None if text is None else render_tracker(text),
        topic=topic,
        carriers=carriers,
    )
    return await run_nested(
        planner_agent,
        _dispatch_prompt(planner_deps),
        deps=deps,
        nested_deps=planner_deps,
        usage=usage,
        name="assumptions_planner",
        parent_id=parent_id,
        on_failure=lambda message: PlanFailure(error=message),
        request_limit=PLANNER_REQUEST_LIMIT,
    )


async def show_assumptions_planned(
    deps: TurnDeps,
    technologies: list[str] | None,
    horizons: list[int] | None,
    *,
    usage: RunUsage,
    parent_id: str | None,
) -> dict[str, Any]:
    """The consultant's tool: plan when there is something to plan, then draw.

    A consultant-given technology list skips the planner (the user named
    them); so does a turn without a model. A catalogue the app refuses or a
    planner that fails is reported under `planner` and the default plan is
    drawn, so the chart always appears. The result keeps the figure
    reference at the top level for the chat's figure chip.
    """
    planner: dict[str, Any]
    plan: dict[str, Any] | None = None
    if technologies is not None:
        planner = {"status": "skipped", "reason": "explicit technologies"}
    elif deps.model is None:
        planner = {"status": "skipped", "reason": "no model configured"}
    else:
        try:
            catalogue = await fetch_assumptions_catalogue(deps, horizons)
        except ModelRetry as e:
            planner = {"status": "failed", "error": str(e)}
        else:
            outcome = await run_assumptions_planner(
                deps,
                horizons=[int(h) for h in catalogue.get("horizons") or []],
                catalogue=list(catalogue.get("catalogue") or []),
                default_plan=dict(catalogue.get("default_plan") or {}),
                usage=usage,
                parent_id=parent_id,
            )
            if isinstance(outcome, AssumptionsPlan):
                plan = outcome.model_dump(exclude={"rationale"})
                planner = {
                    "status": "planned",
                    "summary": outcome.plain_summary,
                    "rationale": outcome.rationale,
                }
            else:
                planner = {"status": "failed", "error": outcome.error}
    result = await show_assumptions_impl(deps, technologies, horizons, plan=plan)
    result["planner"] = planner
    return result
