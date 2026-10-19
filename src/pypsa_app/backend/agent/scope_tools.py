"""The consultant's two research dispatches: scope a question, research policy.

Each runs a nested agent (`scoper`, `policy_researcher`) and hands the
outer model the typed brief as a dict. Both show whenever the turn carries
a knowledge config, with or without a project: a question-answering
session scopes the same way a study does, it just settles nothing.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent_contract.knowledge import ALL_SECTORS, Countries, Model, Sectors
from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import DEFAULT_MODEL
from pypsa_app.backend.agent.policy_researcher import run_policy_researcher
from pypsa_app.backend.agent.scoper import run_scoper

scope_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


async def _scope_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the dispatches unless the turn carries a knowledge config."""
    return tool_def if ctx.deps.knowledge is not None else None


@effects.tool(scope_toolset, touches=frozenset(), prepare=_scope_enabled)
async def scope_question(  # noqa: PLR0913 the dispatch's full framing, keyword-only
    ctx: RunContext[TurnDeps],
    question: str,
    countries: Countries,
    *,
    model: Model = DEFAULT_MODEL,
    carriers: list[str] | None = None,
    sectors: Sectors = ALL_SECTORS,
    topic_id: str | None = None,
    follow_up: bool = False,
) -> dict[str, Any]:
    """Scope an energy question against the knowledge base.

    Call it once per question about how the model treats a topic, never for
    a network already in the project: its numbers, and whether they look
    right, come from plot_network and the brief it returns. Call it again
    only when the brief said carriers_needed and the user names a
    technology, or for a follow-up the
    brief does not answer; pass the brief's topic id as topic_id and
    follow_up true both times, so the scoper opens only the carriers named
    and skips the rest.

    A nested scoper reads the studied countries' data quality, picks the one topic
    card that fits, opens the carrier cards the question or `carriers` name
    (a carrier is one technology or demand: onshore wind, heat pumps,
    aviation demand), and the methods the topic names. Returns a brief:
    data_quality (every family's worst grade, and flags only where data the
    answer rests on is absent, usually none), the topic's approach,
    trade_offs (where the study leans in and what it pays for that: raised
    at the question each bears on) and limitations (what the model does not
    capture: stated once, at the end), carriers with their rungs and whether
    each executes
    here, carriers_needed (true when no carrier was named: ask the user
    which technology they care about, offering carrier_options or none in
    particular), methods, and a
    plain_summary to relay. Or {"error": ..., "nearest_topic": ...} when no
    card fits.

    Args:
        question: The user's question, in their words.
        countries: "all" for every country the model covers (the default
            study), or the two-letter ISO codes the user narrowed the study
            to (Germany is DE).
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        carriers: The carriers the user named, as list_carriers ids or plain
            technology names; omit on the first call when the question names none.
        sectors: The sectors the study couples once settled: "all" (the model
            default, every sector on), ["electricity"] for power only, or the
            coupled sectors (transport, heating, biomass, industry, shipping,
            aviation, agriculture, fossil_fuels); the carrier options follow it.
        topic_id: The chosen topic: the one the landing tile or a hand-off
            names on the first call, the brief's on every later one.
        follow_up: True on every call after the first, with the brief's
            topic_id, so the scoper opens only the carriers named.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_scoper(
        ctx.deps,
        question=question,
        countries=countries,
        model=model,
        carriers=carriers,
        sectors=sectors,
        topic_id=topic_id,
        follow_up=follow_up,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()


@effects.tool(scope_toolset, touches=frozenset(), prepare=_scope_enabled)
async def research_policy(
    ctx: RunContext[TurnDeps],
    question: str,
    countries: Countries,
    model: Model = DEFAULT_MODEL,
    technologies: list[str] | None = None,
    topic_id: str | None = None,
) -> dict[str, Any]:
    """Research the policy registry for a question's targets, mandates,
    subsidies and phase-outs.

    A nested researcher reads the registry once and judges its rows against
    the specs' settled framing. For a list of countries it reads each
    country's rows; for "all" it reads the EU-level rows and summarises how
    many of the model's countries have national rows collected, so a
    national instrument needs a narrowed follow-up. Returns a brief: the
    per-table coverage,
    items (the rows that would change a number or a setting in the study,
    each with the name and source_url a Policy Context bullet shows and the
    table and record_id its refs comment tracks), background (rows it saw
    that do not bear directly on the study, kept for a follow-up and never
    brought up unasked), gaps, and a plain_summary about the items. Or
    {"error": ...} when the registry holds nothing usable.

    Args:
        question: The user's question, in their words.
        countries: "all" for every country the model covers, or the
            two-letter ISO codes the study narrows to.
        model: pypsa-eur for Europe (the default), pypsa-earth elsewhere.
        technologies: The technologies at stake, taxonomy tokens or aliases.
        topic_id: The topic card the study runs on, when one is chosen.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_policy_researcher(
        ctx.deps,
        question=question,
        countries=countries,
        model=model,
        technologies=technologies,
        topic_id=topic_id,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()
