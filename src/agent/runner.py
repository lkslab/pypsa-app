"""The Runner: a nested agent that writes bundle.yaml, the recipe a submission runs.

The consultant never writes the bundle. Once the tracker's pre-bundle keys
stand it dispatches this agent with a brief of what the conversation
settled beyond the tracker, and relays the typed brief it returns; the
user's confirmation and `submit_bundle` stay with the consultant. Later
iterations go the same way: a diagnostician's fix, a refinement or a
sensitivity the user asked for. So the bundle contract, which config key
carries which tracker agreement, how a lever cites its card, how a scenario
is declared, what the referee's fail codes mean, lives here and nowhere
the consultant reads. `run.*` is never the Runner's: the harness writes
the scenario list, the scenarios file and the sharing decision itself.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
call forwarded to the outer stream tagged "runner". The Runner reads the
tracker and the cards it names (model taken from the tracker), writes the
bundle through the artifact back-channel, works down the referee's verdict,
and previews the fold (`GET /agent/bundle/preview`) before it answers.
"""

from dataclasses import dataclass
from typing import Any, Literal

import httpx
import yaml
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import (
    edit_artifact_impl,
    read_artifact_impl,
    write_artifact_impl,
)
from agent.check_tools import fail_lines
from agent.deps import TurnDeps, back_channel_error, json_dict
from agent.deps import headers as _headers
from agent.diagnostician import Fix
from agent.knowledge import CarrierBook, Model
from agent.knowledge_tools import (
    DEFAULT_MODEL,
    get_carrier_impl,
    get_method_impl,
    get_topic_card_impl,
    list_carriers_impl,
)
from agent.subagent import run_nested

RUNNER_INSTRUCTIONS = """\
You write bundle.yaml, the recipe one submission runs, and return a typed
brief. You never talk to the user and never change tracker.yaml; the
consultant relays your brief, gets the confirmation and submits. Every
value you write is settled in the tracker, named by a card or stated in
the brief; never invent a key or a value.

Read tracker.yaml first (your card tools take the model from it), then
bundle.yaml unless the purpose is initial. Open the topic card, every card
under the tracker's carriers key and every method under methods: a carrier
section's levers name the config keys, its boundary ladder the rungs, and
only L0 and L1 execute.

The bundle: schema_version "1", problem (the question), model,
version_anchor from the topic card, methods equal to the tracker's,
iterations 1..N append-only. Trigger: iteration 1 {kind: initial}; a fix
{kind: result-observation, observed: <cause>, source: <failed run id>}; a
refinement or sensitivity {kind: user-request}. Common changes carry the
frame, one change per settled key citing {book: tracker, card: <key>,
rung: L0}: countries (a list; "all" sets nothing), foresight,
planning_horizons, clustering.cluster_network.n_clusters,
clustering.temporal.averaging (false for hourly), co2_budget.upper as the
whole {year: fraction} mapping or null when uncapped (null still needs the
change), sector.enabled plus each sector.<toggle> only when sectors is
narrowed, one costs.overwrites entry per assumptions line. A lever cites
its carrier card (book, id, a ladder rung) or a method (book: methods); a
method's own entries arrive through the fold, never transcribe them. Each
tracker scenario becomes a scenarios entry, same names and order, holding
only the changes its varies sentence names; a scenario never sets
foresight, planning_horizons or data.*. Never write run.*: the harness
owns it (run.name, run.scenarios, run.shared_resources). Every tracker
note becomes a cited change, or a notes_handled line saying why it needs
none.

Later iterations never edit an earlier one. A fix goes into the failed
scenario's changes when the cause is that case's alone, else into common
changes with supersedes "<iteration>/<index>" of the change it replaces; a
changed scenario redeclares the whole set. A refinement supersedes the
frame changes it moves; a sensitivity redeclares the set with the new
case. When a request needs a tracker value the tracker lacks, return
BundleFailure naming the key.

Write with write_bundle, then clear every [FAIL] with edit_bundle: schema,
frame-missing (a settled key without its change), frame-mismatch (value
differs from the tracker), frame-not-tracker (a frame key citing a card),
scenarios-mismatch and methods-mismatch (names or order), run-key-reserved,
scenario-key-global, kind-rung-mismatch (config above L1), key-not-in-schema
and dead-key (take the card's lever key). Call preview_submission once and
read the fold: targets, the sharing policy with its reason, any gate line
still failing. Return BundleBrief: the frame in words, per scenario its
changes with the card each cites, methods, notes_handled, targets,
sharing_policy and sharing_reason, open_findings (warn lines and any fail
you could not clear) and a plain_summary of two to four sentences for a
lay reader.
"""

# The tracker read, the bundle read, the topic card, up to three carriers,
# two methods, the write, the preview, up to three edits, the brief, with
# two requests to spare.
RUNNER_REQUEST_LIMIT = 16

RunnerArtifact = Literal["tracker.yaml", "bundle.yaml"]
Purpose = Literal["initial", "fix", "refinement", "sensitivity"]
Trigger = Literal["initial", "result-observation", "user-request"]


class ScenarioChanges(BaseModel):
    """One scenario's changes in words, each with the card it cites."""

    name: str
    # "<what> (cites <book>/<card> <rung>): <why>", one per change.
    changes: list[str] = Field(default_factory=list)


class BundleBrief(BaseModel):
    """What the Runner put into bundle.yaml, for the consultant to relay."""

    iteration: int
    trigger: Trigger
    # One sentence per frame key, the value in words.
    frame: list[str] = Field(default_factory=list)
    # The levers of the common changes with their citations, in words.
    common_changes: list[str] = Field(default_factory=list)
    scenarios: list[ScenarioChanges] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    # "<note> -> <how it was handled>", one per tracker note.
    notes_handled: list[str] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    sharing_policy: str = ""
    sharing_reason: str = ""
    # Warn lines, and any fail the Runner could not clear.
    open_findings: list[str] = Field(default_factory=list)
    plain_summary: str


class BundleFailure(BaseModel):
    """The bundle could not be written; names the tracker key to settle first
    when that is the reason."""

    error: str


@dataclass
class RunnerDeps:
    turn: TurnDeps
    brief: str
    purpose: Purpose = "initial"
    fix: Fix | None = None
    source_run_id: str | None = None
    # Filled from tracker.yaml by read_artifact; the card tools read it.
    model: Model = DEFAULT_MODEL


runner_agent: Agent[RunnerDeps, BundleBrief | BundleFailure] = Agent(
    deps_type=RunnerDeps,
    output_type=(BundleBrief, BundleFailure),
    instructions=RUNNER_INSTRUCTIONS,
)


def _tracker_model(text: str) -> Model | None:
    """The tracker's settled model, or None when it is not settled or the
    text does not parse. Lenient by design: the referee checks the shape."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    keys = doc.get("keys") if isinstance(doc, dict) else None
    entry = keys.get("model") if isinstance(keys, dict) else None
    value = entry.get("value") if isinstance(entry, dict) else None
    if value in ("pypsa-eur", "pypsa-earth"):
        model: Model = value
        return model
    return None


async def preview_submission_impl(deps: TurnDeps) -> dict[str, Any]:
    """The fold the next submit would dispatch, through the back-channel.

    A non-2xx answer is information for the Runner (the gate refused the
    bundle, or nothing exists yet), never a retry; it comes back under
    `error`. A 2xx body gains `fix`, every failing finding as a
    '[FAIL] code: msg' line.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/bundle/preview",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not preview the submission: {e}"}
    if not response.is_success:
        return {"error": back_channel_error(response)}
    body = json_dict(response)
    body["fix"] = fail_lines(body)
    return body


async def _cards_enabled(
    ctx: RunContext[RunnerDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the card tools when the turn carries no knowledge base: a frame-only
    bundle is still writable from the tracker alone."""
    return tool_def if ctx.deps.turn.knowledge is not None else None


@runner_agent.tool
async def read_artifact(ctx: RunContext[RunnerDeps], name: RunnerArtifact) -> str:
    """Read tracker.yaml or bundle.yaml as it stands. Read the tracker first:
    it settles the model your card tools read, and every frame value.
    bundle.yaml does not exist before the first write_bundle."""
    text = await read_artifact_impl(ctx.deps.turn, name)
    if name == "tracker.yaml":
        model = _tracker_model(text)
        if model is not None:
            ctx.deps.model = model
    return text


@runner_agent.tool
async def write_bundle(ctx: RunContext[RunnerDeps], content: str) -> dict[str, Any]:
    """Write the whole of bundle.yaml and run the referee's static checks:
    structure, every config key against the checkout and its cited card,
    the frame against the tracker.

    Returns the verdict: fix every finding at level fail with edit_bundle.
    The write persists either way.
    """
    return await write_artifact_impl(ctx.deps.turn, "bundle.yaml", content)


@runner_agent.tool
async def edit_bundle(
    ctx: RunContext[RunnerDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in bundle.yaml; same checks."""
    return await edit_artifact_impl(
        ctx.deps.turn, "bundle.yaml", old_string, new_string
    )


@runner_agent.tool(prepare=_cards_enabled)
async def get_topic_card(ctx: RunContext[RunnerDeps], topic_id: str) -> dict[str, Any]:
    """Open the tracker's topic card as it applies to the study's model: its
    version anchor is the bundle's, its methods and defaults name keys.

    Args:
        topic_id: The tracker's topic_card value.
    """
    return await get_topic_card_impl(ctx.deps.turn, ctx.deps.model, topic_id)


@runner_agent.tool(prepare=_cards_enabled)
async def list_carriers(ctx: RunContext[RunnerDeps]) -> dict[str, list[dict[str, str]]]:
    """List the carrier cards with a section for the study's model, by book,
    when a lever the brief names has no card in the tracker's carriers key."""
    return await list_carriers_impl(ctx.deps.turn, ctx.deps.model)


@runner_agent.tool(prepare=_cards_enabled)
async def get_carrier(
    ctx: RunContext[RunnerDeps], carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """Fetch one carrier card, reduced to the study's model: its section's
    levers name the config keys a change may take, its boundary ladder the
    rungs; the result names the book the citation needs.

    Args:
        carrier_id: A card id from the tracker's carriers key or list_carriers.
        book: Optional; narrows the lookup when known, else both books are searched.
    """
    return await get_carrier_impl(ctx.deps.turn, ctx.deps.model, carrier_id, book)


@runner_agent.tool(prepare=_cards_enabled)
async def get_method(ctx: RunContext[RunnerDeps], method_id: str) -> dict[str, Any]:
    """Fetch one method the tracker cites, reduced to the study's model. Its
    config entries fold in on their own; never copy them into the bundle.

    Args:
        method_id: A method id from the tracker's methods key.
    """
    return await get_method_impl(ctx.deps.turn, ctx.deps.model, method_id)


@runner_agent.tool
async def preview_submission(ctx: RunContext[RunnerDeps]) -> dict[str, Any]:
    """Fold the bundle the way submit will: the base config with run.* set
    by the harness, the scenarios file, every scenario's targets and verify
    paths, the sharing policy with its reason, and the gate's remaining
    fail lines under fix. Dispatches nothing. Call it once, after the
    verdict is clean.
    """
    return await preview_submission_impl(ctx.deps.turn)


def _prompt(
    brief: str, purpose: Purpose, fix: Fix | None, source_run_id: str | None
) -> str:
    lines = [f"Purpose: {purpose}", f"Brief from the consultant:\n{brief.strip()}"]
    if fix is not None:
        lines.append(
            f"Fix from the diagnostician (run {source_run_id or 'unknown'}): "
            f"file={fix.file} key={fix.key} old={fix.old_value!r} "
            f"new={fix.new_value!r}; why: {fix.why}"
        )
    return "\n".join(lines)


async def run_runner(
    deps: TurnDeps,
    *,
    brief: str,
    purpose: Purpose = "initial",
    fix: Fix | None = None,
    source_run_id: str | None = None,
    usage: RunUsage,
    parent_id: str | None = None,
) -> BundleBrief | BundleFailure:
    """Write bundle.yaml from the tracker, the cards and the brief, returning
    what landed or why not. A fix iteration without the fix never runs."""
    if purpose == "fix" and fix is None:
        return BundleFailure(error="a fix iteration needs the diagnostician's fix")
    return await run_nested(
        runner_agent,
        _prompt(brief, purpose, fix, source_run_id),
        deps=deps,
        nested_deps=RunnerDeps(
            turn=deps,
            brief=brief,
            purpose=purpose,
            fix=fix,
            source_run_id=source_run_id,
        ),
        usage=usage,
        name="runner",
        parent_id=parent_id,
        on_failure=lambda message: BundleFailure(error=message),
        request_limit=RUNNER_REQUEST_LIMIT,
    )
