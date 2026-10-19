"""The Runner: a nested agent that writes bundle.yaml, the recipe a submission runs.

The consultant never writes the bundle. Once the specs' pre-bundle keys
stand it dispatches this agent with a brief of what the conversation
settled beyond the specs, and relays the typed brief it returns; the
user's confirmation and `submit_bundle` stay with the consultant. Later
iterations go the same way: a diagnostician's fix, a refinement or a
sensitivity the user asked for. So the bundle contract, which config key
carries which specs agreement, how a lever cites its card, how a scenario
is declared, what the referee's fail codes mean, lives here and nowhere
the consultant reads. `run.*` is never the Runner's: the harness writes
the scenario list, the scenarios file and the sharing decision itself.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
call forwarded to the outer stream tagged "runner". The Runner reads the
specs and the cards it names (model taken from the specs), writes the
bundle through the artifact services, works down the referee's verdict,
and previews the fold (`preview_submission`) before it answers.
"""

from dataclasses import dataclass
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage

from agent_contract.knowledge import CarrierBook, Model
from pypsa_app.backend.agent import calls, effects
from pypsa_app.backend.agent.artifact_tools import (
    edit_artifact_impl,
    read_artifact_impl,
    write_artifact_impl,
)
from pypsa_app.backend.agent.check_tools import fail_lines
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.diagnostician import Fix
from pypsa_app.backend.agent.knowledge_tools import (
    DEFAULT_MODEL,
    get_carrier_impl,
    get_method_impl,
    get_topic_card_impl,
    list_carriers_impl,
)
from pypsa_app.backend.agent.subagent import run_nested
from pypsa_app.backend.agent.workdir import (
    read_file_impl,
    read_session_file_impl,
    write_session_file_impl,
)
from pypsa_app.backend.services.agent import bundle_actions

# The instruction text lives in the context tree, `agents/runner.md`.
RUNNER_INSTRUCTIONS = TREE.nested("runner").body

# The specs read, the bundle read, the topic card, up to three carriers,
# two methods, the write, the preview, up to three edits, the brief (16),
# plus, for a study that replaces an input or adds a constraint file, a
# workdir read or two, a session file write, a read-back and one more edit
# round for the staging fail codes, with three requests to spare.
RUNNER_REQUEST_LIMIT = TREE.nested("runner").request_limit

RunnerArtifact = Literal["specs.yaml", "bundle.yaml"]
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
    # "<note> -> <how it was handled>", one per specs note.
    notes_handled: list[str] = Field(default_factory=list)
    # "<path> (<origin>)" per file submit stages in the submission
    # directory: a method payload's rule or script, the bundle's own
    # code/data/rule change.
    staged_files: list[str] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    sharing_policy: str = ""
    sharing_reason: str = ""
    # Warn lines, and any fail the Runner could not clear.
    open_findings: list[str] = Field(default_factory=list)
    plain_summary: str


class BundleFailure(BaseModel):
    """The bundle could not be written; names the specs key to settle first
    when that is the reason."""

    error: str


@dataclass
class RunnerDeps:
    turn: TurnDeps
    brief: str
    purpose: Purpose = "initial"
    fix: Fix | None = None
    source_run_id: str | None = None
    # Filled from specs.yaml by read_artifact; the card tools read it.
    model: Model = DEFAULT_MODEL


runner_agent: Agent[RunnerDeps, BundleBrief | BundleFailure] = Agent(
    deps_type=RunnerDeps,
    output_type=(BundleBrief, BundleFailure),
    instructions=RUNNER_INSTRUCTIONS,
)


def _specs_model(text: str) -> Model | None:
    """The specs' settled model, or None when it is not settled or the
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
    """The fold the next submit would dispatch.

    A refusal is information for the Runner (the gate refused the
    bundle, or nothing exists yet), never a retry; it comes back under
    `error`. A preview body gains `fix`, every failing finding as a
    '[FAIL] code: msg' line, and carries `staged_files`, what submit
    would stage in the submission directory.
    """
    body = await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: bundle_actions.preview_session_bundle(
                access, calls.session_of(db, deps)
            ),
            action="preview_submission",
            write=False,
        ),
    )
    if "error" in body:
        return body
    body["fix"] = fail_lines(body)
    return body


async def _cards_enabled(
    ctx: RunContext[RunnerDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the card tools when the turn carries no knowledge base: a frame-only
    bundle is still writable from the specs alone."""
    return tool_def if ctx.deps.turn.knowledge is not None else None


@effects.tool(runner_agent, touches=frozenset())
async def read_artifact(ctx: RunContext[RunnerDeps], name: RunnerArtifact) -> str:
    """Read specs.yaml or bundle.yaml as it stands. Read the specs first:
    it settles the model your card tools read, and every frame value.
    bundle.yaml does not exist before the first write_bundle."""
    text = await read_artifact_impl(ctx.deps.turn, name)
    if name == "specs.yaml":
        model = _specs_model(text)
        if model is not None:
            ctx.deps.model = model
    return text


@effects.tool(runner_agent, touches=frozenset())
async def write_bundle(ctx: RunContext[RunnerDeps], content: str) -> dict[str, Any]:
    """Write the whole of bundle.yaml and run the referee's static checks:
    structure, every config key against the checkout and its cited card,
    the frame against the specs.

    Returns the verdict: fix every finding at level fail with edit_bundle.
    The write persists either way.
    """
    return await write_artifact_impl(ctx.deps.turn, "bundle.yaml", content)


@effects.tool(runner_agent, touches=frozenset())
async def edit_bundle(
    ctx: RunContext[RunnerDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in bundle.yaml; same checks."""
    return await edit_artifact_impl(
        ctx.deps.turn, "bundle.yaml", old_string, new_string
    )


@effects.tool(runner_agent, touches=frozenset(), prepare=_cards_enabled)
async def get_topic_card(ctx: RunContext[RunnerDeps], topic_id: str) -> dict[str, Any]:
    """Open the specs' topic card as it applies to the study's model: its
    version anchor is the bundle's, its methods and defaults name keys.

    Args:
        topic_id: The specs' topic_card value.
    """
    return await get_topic_card_impl(ctx.deps.turn, ctx.deps.model, topic_id)


@effects.tool(runner_agent, touches=frozenset(), prepare=_cards_enabled)
async def list_carriers(
    ctx: RunContext[RunnerDeps],
) -> dict[CarrierBook, list[dict[str, str]]]:
    """List the carrier cards with a section for the study's model, by book,
    when a lever the brief names has no card in the specs' carriers key."""
    return await list_carriers_impl(ctx.deps.turn, ctx.deps.model)


@effects.tool(runner_agent, touches=frozenset(), prepare=_cards_enabled)
async def get_carrier(
    ctx: RunContext[RunnerDeps], carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """Fetch one carrier card, reduced to the study's model: its section's
    levers name the config keys a change may take, its boundary ladder the
    rungs; the result names the book the citation needs.

    Args:
        carrier_id: A card id from the specs' carriers key or list_carriers.
        book: Optional; narrows the lookup when known, else both books are searched.
    """
    return await get_carrier_impl(ctx.deps.turn, ctx.deps.model, carrier_id, book)


@effects.tool(runner_agent, touches=frozenset(), prepare=_cards_enabled)
async def get_method(ctx: RunContext[RunnerDeps], method_id: str) -> dict[str, Any]:
    """Fetch one method the specs cites, reduced to the study's model. Its
    config entries fold in on their own; never copy them into the bundle.

    Args:
        method_id: A method id from the specs' methods key.
    """
    return await get_method_impl(ctx.deps.turn, ctx.deps.model, method_id)


@effects.tool(runner_agent, touches=frozenset())
async def preview_submission(ctx: RunContext[RunnerDeps]) -> dict[str, Any]:
    """Fold the bundle the way submit will: the base config with run.* set
    by the harness, the scenarios file, every scenario's targets and verify
    paths, the sharing policy with its reason, the staged files submit
    writes to the submission directory (path, role, origin), and the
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


@effects.tool(runner_agent, touches=frozenset(), prepare=_workdir_enabled)
async def read_workdir_file(ctx: RunContext[RunnerDeps], path: str) -> str:
    """Read a file of the workflow checkout, workdir-relative: the model
    input a data change replaces, or the file a code change revises.
    Capped at the exec output size.

    Args:
        path: The workdir-relative path, e.g. data/agg_p_nom_minmax.csv.
    """
    return await read_file_impl(ctx.deps.turn, path)


@effects.tool(runner_agent, touches=frozenset())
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


@effects.tool(runner_agent, touches=frozenset())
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
            f"key={fix.key} old={fix.old_value!r} "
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
    """Write bundle.yaml from the specs, the cards and the brief, returning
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
