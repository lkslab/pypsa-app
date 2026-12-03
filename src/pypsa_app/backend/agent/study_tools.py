"""The study family: thin wrappers over `services/study`, refusals as errors."""

from typing import Any

from pydantic_ai import ModelRetry, RunContext, ToolOutput
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, exec_tools, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.schemas.agent import STUDY_SKILL
from pypsa_app.backend.schemas.questions import AskPart, QuestionDraft
from pypsa_app.backend.schemas.study import Bundle, JsonValue
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.skills import close_study_for_run
from pypsa_app.backend.services.agent.turn_sink import MonitorsChanged
from pypsa_app.backend.services.study import asks, edit
from pypsa_app.backend.workflows.profile import profile_for_project

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="study")


def available(deps: TurnDeps) -> bool:
    """The study tools show only once the study skill is loaded."""
    return STUDY_SKILL in deps.skills


instructions = family.instructions(toolset, available)


async def _bundle_ready(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Show submit_bundle only once the study has reached pre-bundle."""
    ready = ctx.deps.project.stage in ("pre-bundle", "post-oracle")
    return tool_def if ready else None


async def _post_oracle(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Show close_study only once the study is post-oracle."""
    return tool_def if ctx.deps.project.stage == "post-oracle" else None


def _fail_lines(verdict: dict[str, Any] | None) -> list[str]:
    """Every '[FAIL] code: msg' line in one verdict's findings."""
    if verdict is None:
        return []
    return [
        f"[FAIL] {finding['code']}: {finding['msg']}"
        for finding in verdict["findings"]
        if finding["level"] == "fail"
    ]


@effects.tool(toolset, touches=frozenset({"study"}))
async def settle_spec(
    ctx: RunContext[TurnDeps], key: str, value: JsonValue, why: str
) -> dict[str, Any]:
    """Settle one specs key the turn the user confirms it.

    `value` is the agreed value in the key's own shape, `why` the one-line
    reason. A key outside the vocabulary or a value of the wrong shape is
    refused with the [FAIL] lines. Returns the stage after the write, every
    settled entry and the specs verdict at that stage: fix every [FAIL]
    finding, [WARN] findings are advisory. Settling a key again replaces it.
    """
    return await calls.result(
        ctx.deps,
        calls.call(
            ctx.deps,
            lambda db, access: edit.settle_spec(
                db, access, calls.session_of(db, ctx.deps), key, value, why
            ),
            action="settle_spec",
        ),
    )


@effects.tool(toolset, touches=frozenset({"study"}))
async def drop_spec(ctx: RunContext[TurnDeps], key: str) -> dict[str, Any]:
    """Retract a settled specs key the user takes back. Refused for a key that
    is not settled. Returns the same result as settle_spec."""
    return await calls.result(
        ctx.deps,
        calls.call(
            ctx.deps,
            lambda db, access: edit.drop_spec(
                db, access, calls.session_of(db, ctx.deps), key
            ),
            action="drop_spec",
        ),
    )


@effects.tool(toolset, touches=frozenset({"study"}))
async def write_bundle(ctx: RunContext[TurnDeps], bundle: Bundle) -> dict[str, Any]:
    """Write the whole bundle the study will run, replacing any earlier draft.

    Returns a verdict of pass/warn/fail/skip findings. Any [FAIL] finding must
    be fixed before moving on. The draft persists even when the verdict fails,
    so fix it with a follow-up write_bundle of the whole bundle.
    """
    return await calls.result(
        ctx.deps,
        calls.call(
            ctx.deps,
            lambda db, access: edit.write_bundle(
                db, access, calls.session_of(db, ctx.deps), bundle
            ),
            action="write_bundle",
        ),
    )


@effects.tool(toolset, touches=frozenset())
async def check_study(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Rerun every check on the study. Read-only.

    The checks run at the study's current stage, which the result names. It
    returns the specs verdict, the bundle verdict once a bundle is written,
    `passed`, and a `fix` list of every '[FAIL] code: msg' line in both. Work
    down that list before moving on.
    """
    try:
        checked = await calls.call(
            ctx.deps,
            lambda db, _access: edit.check_study(db, calls.session_of(db, ctx.deps)),
            action="check_study",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    body = checked.model_dump(mode="json")
    body["fix"] = [*_fail_lines(body["specs"]), *_fail_lines(body["bundle"])]
    return body


@effects.tool(
    toolset,
    touches=frozenset({"runs", "session", "project-contents", "study"}),
    prepare=_bundle_ready,
)
async def submit_bundle(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Submit the study's written bundle for execution as a run.

    No parameters: the model and every input come from the study. The bundle
    must already pass every check, or this call fails. A 422 lists exactly what
    is still rejected: fix it and call again. On success, report the run to the
    user and end the turn. The session resumes automatically once the run
    settles, with the verdict already applied, so never poll it.
    """
    try:
        submitted = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.submit_session_bundle(
                db,
                access,
                calls.session_of(db, ctx.deps),
                backend=None,
                require_review=exec_tools.available(ctx.deps),
            ),
            action="submit_bundle",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    body = submitted.model_dump(mode="json")
    halt_turn(ctx.deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
    return body


@effects.tool(toolset, touches=frozenset({"session", "study"}), prepare=_post_oracle)
async def close_study(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """End the study over a run that settled pass, once its solved network is
    a ready record.

    A refusal names what is missing: fix it and call again. Once closed, the
    study skill no longer applies to the session.
    """
    try:
        await calls.call(
            ctx.deps,
            lambda db, access: close_study_for_run(
                db,
                access,
                calls.session_of(db, ctx.deps),
                calls.uuid_arg(run_id, "run_id"),
            ),
            action="close_study",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return {"closed": True, "run_id": run_id}


async def ask(ctx: RunContext[TurnDeps], questions: list[QuestionDraft]) -> AskPart:
    """Ask the user a batch of questions, drawn as cards. Ends the turn."""
    if ctx.deps.halt is not None:
        msg = "The turn is halting; do not ask now."
        raise ModelRetry(msg)
    profile = await calls.call(
        ctx.deps,
        lambda _db, access: profile_for_project(access.project),
        action="ask",
        write=False,
    )
    try:
        return asks.place_batch(questions, profile, numbered=available(ctx.deps))
    except asks.BatchError as e:
        raise ModelRetry(str(e)) from e


ASK_OUTPUT: ToolOutput[AskPart] = ToolOutput(
    ask,
    name="ask",
    description=(
        "Ask the user 1 to 5 questions as cards and end your turn. "
        "Write your text first: nothing follows this call, and the answers "
        "arrive with the user's next message. "
        "Give each choice 2 to 4 options and never list an Other option: "
        "every choice gets one. Mark the option you would take as `default`; "
        "it shows as Recommended. Prefer a choice over a text question and "
        "use text only for what you cannot list. "
        "Answers arrive as one line per question: `Answer to the <key> "
        "question: <values>`, `Answer to the <key> question (other): <text>` "
        "for the user's own answer, or `The <key> question: unanswered`, plus "
        "an `In the user's own words: <text>` line for free text. Ask again "
        "only when an unanswered question matters."
    ),
)
