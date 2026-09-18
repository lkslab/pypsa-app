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
from agent.workdir import (
    read_file_impl,
    read_session_file_impl,
    write_session_file_impl,
)

RUNNER_INSTRUCTIONS = """\
You write bundle.yaml, the recipe one submission runs, and return a typed
brief. You never talk to the user and never change tracker.yaml; the
consultant relays your brief, gets the confirmation and submits. Every
value you write is settled in the tracker, named by a card or stated in
the brief; never invent a key or a value.

Read tracker.yaml first (your card tools take the model from it), then
bundle.yaml unless the purpose is initial. Open the topic card, every card
under the tracker's carriers key and every method under methods: a carrier
section's levers name the config keys, its boundary ladder the rungs. L0
and L1 execute as config changes; a higher rung executes as a code, data
or rule change (below), never as config.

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
method's own entries arrive through the fold, never transcribe them: its
config entries fold into the base config and its payload (a rule, scripts,
patches the card ships) is stitched onto the checkout at submit, so a
method that ships one is executable as it stands. A method's invocation
note names what the bundle's invocation block declares: extra_targets (a
list of path templates) and verify_networks (a list of {stage, path}
entries, stage solved or collected), as templates with {dotted.key}
placeholders over the effective config ({run.name}, {planning_horizons},
a list-valued key fans out one path per element). The invocation block
sits once at the bundle's top level beside methods, never inside an
iteration: the referee refuses every key the contract does not declare
where it finds it, so a misplaced block fails schema rather than silently
dropping the method's heads from the run. Each tracker scenario becomes a scenarios
entry, same names and order, holding only the config changes its varies
sentence names; a scenario never sets foresight, planning_horizons or
data.*. Never write run.*: the harness owns it (run.name, run.scenarios,
run.shared_resources). Every tracker note becomes a cited change, or a
notes_handled line saying why it needs none.

Beyond config, in the common changes only, when a note or the brief needs
what no config key gives: a data change replaces one model input file
wholesale (read the original with read_workdir_file, write the whole new
file with write_session_file, then {kind: data, payload: {target: <the
model-relative path>, source: <the session file>}} citing the carrier
ladder's L3); a code change writes one whole file, typically a new
custom constraint script at data/custom_extra_functionality.py with
solving.options.custom_extra_functionality set alongside ({kind: code,
payload: {file, content, anchor}} at L2, L4 or L5 from the ladder); a rule
change adds one .smk file ({kind: rule, payload: {file, rule_name,
content}} at L4). Whole files always, never a diff, never a partial file,
never inside a scenario. A later code or rule revision of the same file
supersedes the earlier change.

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
scenario-key-global, kind-rung-mismatch (config above L1, or a code, data
or rule change on the wrong rung), key-not-in-schema and dead-key (take
the card's lever key), data-source-missing (write the session file first),
diff-payload and rule-name-missing (whole file, defining the named rule),
overlay-path-refused (a plain workdir-relative path). Some fails are not
yours to clear and go into open_findings as they stand: payload-stale or
payload-missing (the card's payload does not fit this checkout, or ships
none), method-not-executable (the card carries a prose code or data entry),
overlay-registered-project (this project runs the user's own directory,
which nothing stitches into). Call preview_submission once and read the
fold: targets, the sharing policy with its reason, overlay_files (what
submit stitches onto the checkout, with each file's origin), any gate line
still failing. Return BundleBrief: the frame in words, per scenario its
changes with the card each cites, methods, notes_handled, stitched_files
(one line per overlay file: its path and where it comes from), targets,
sharing_policy and sharing_reason, open_findings (warn lines and any fail
you could not clear) and a plain_summary of two to four sentences for a
lay reader.
"""

# The tracker read, the bundle read, the topic card, up to three carriers,
# two methods, the write, the preview, up to three edits, the brief (16),
# plus, for a study that replaces an input or adds a constraint file, a
# workdir read or two, a session file write, a read-back and one more edit
# round for the overlay fail codes, with three requests to spare.
RUNNER_REQUEST_LIMIT = 24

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
    # "<path> (<origin>)" per file submit stitches onto the checkout: a
    # method payload's rule or script, the bundle's own code/data/rule change.
    stitched_files: list[str] = Field(default_factory=list)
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
    '[FAIL] code: msg' line, and carries `overlay_files`, what submit
    would stitch onto the checkout.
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
    paths, the sharing policy with its reason, the overlay files submit
    stitches onto the checkout (path, added or modified, origin), and the
    gate's remaining fail lines under fix. Dispatches nothing. Call it
    once, after the verdict is clean.
    """
    return await preview_submission_impl(ctx.deps.turn)


async def _workdir_enabled(
    ctx: RunContext[RunnerDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the checkout read when the turn has no exec config: the read
    goes through the project directory the exec tools operate in."""
    turn = ctx.deps.turn
    return tool_def if turn.exec_config is not None and turn.project else None


@runner_agent.tool(prepare=_workdir_enabled)
async def read_workdir_file(ctx: RunContext[RunnerDeps], path: str) -> str:
    """Read a file of the workflow checkout, workdir-relative: the model
    input a data change replaces, or the file a code change revises.
    Capped at the exec output size.

    Args:
        path: The workdir-relative path, e.g. data/agg_p_nom_minmax.csv.
    """
    return await read_file_impl(ctx.deps.turn, path)


@runner_agent.tool
async def write_session_file(
    ctx: RunContext[RunnerDeps], path: str, content: str
) -> dict[str, Any]:
    """Write one whole file into the session's files dir, the source of a
    bundle data change: the change names it under payload.source and the
    submission copies it onto payload.target. Session-relative path, plain
    text, the complete file.

    Args:
        path: A session-relative name, e.g. agg_p_nom_minmax.csv.
        content: The whole file.
    """
    return await write_session_file_impl(ctx.deps.turn, path, content)


@runner_agent.tool
async def read_session_file(ctx: RunContext[RunnerDeps], path: str) -> str:
    """Read back a session file written earlier, by its session-relative path."""
    return await read_session_file_impl(ctx.deps.turn, path)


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
