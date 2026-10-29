"""The reports family: reading, saving and editing the session's bound report."""

from datetime import datetime
from http import HTTPStatus
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.agent import ReportRefPart
from pypsa_app.backend.services.agent import turn_actions

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="reports")


def available(deps: TurnDeps) -> bool:
    """The report tools show on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available)


def _parse_timestamp(value: str | None) -> datetime | None:
    """A model-supplied ISO `updated_at` token, the refusal a bad one earned."""
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as e:
        raise CallRefusal(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            f"updated_at is not a valid timestamp: {value!r}",
        ) from e


@effects.tool(toolset, touches=frozenset())
async def read_report(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read the session's bound report, its markdown and the `updated_at`
    token save_report needs to save over it, or {"error": "No report yet"}
    before the session's first save.
    """
    deps = ctx.deps
    try:
        report = await calls.call(
            deps,
            lambda db, access: turn_actions.read_report_action(
                db, access, calls.session_of(db, deps)
            ),
            action="read_report",
            write=False,
        )
    except CallRefusal as e:
        if e.status == HTTPStatus.NOT_FOUND:
            return {"error": "No report yet"}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return report.model_dump(mode="json")


@effects.tool(
    toolset,
    touches=frozenset({"reports", "project-contents"}),
    part=ReportRefPart,
)
async def save_report(
    ctx: RunContext[TurnDeps],
    markdown: str,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Save the session's whole report, replacing its markdown.

    Pass the `updated_at` token `read_report` or the previous save returned.
    A stale or missing token, once the report already exists, returns
    {"error": ..., "current": {...}} instead of overwriting it. Merge your
    change into `current["markdown"]` and retry with `current["updated_at"]`.

    Code the reader should be able to rerun goes in a ```{python} cell, since
    a plain ```python fence only displays code. A cell's output comes from the
    reader running the report, so never paste output into the markdown. In a
    cell, open a network as `pypsa.Network("<path>")`, where `<path>` is the
    project-relative record path `list_networks` returns. The code runs in the
    project directory, so that path resolves as written, not as a filesystem
    path of your own.
    """
    deps = ctx.deps
    try:
        expected = _parse_timestamp(updated_at)
        saved = await calls.call(
            deps,
            lambda db, access: turn_actions.save_report_action(
                db,
                access,
                calls.session_of(db, deps),
                expected=expected,
                markdown=markdown,
            ),
            action="save_report",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.REPORT_CONFLICT:
            return {"error": e.detail, "current": e.body["current"]}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return saved.model_dump(mode="json")


@effects.tool(
    toolset,
    touches=frozenset({"reports", "project-contents"}),
    part=ReportRefPart,
)
async def edit_report(
    ctx: RunContext[TurnDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one snippet of the session's report with another.

    Quote `old_string` exactly from `read_report`'s markdown. It needs no
    `updated_at` token and applies to the report as it is now, so the user's
    saved edits survive. The snippet must be unique: a missing or repeated one
    returns {"error": ...}, so add surrounding context and retry. An empty
    `old_string` starts an empty report (or a session's first one) with
    `new_string`. In a ```{python} cell, open a network as
    `pypsa.Network("<path>")`, where `<path>` is the project-relative record
    path `list_networks` returns. The code runs in the project directory, so
    that path resolves as written, not as a filesystem path of your own.
    """
    deps = ctx.deps
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: turn_actions.edit_report_action(
                db, access, calls.session_of(db, deps), old_string, new_string
            ),
            action="edit_report",
        ),
    )
