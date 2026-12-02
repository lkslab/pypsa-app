"""The reports family: reading, saving and editing a project's reports by slug."""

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


async def _refusal_result(deps: TurnDeps, e: CallRefusal) -> dict[str, Any]:
    """The error result of a refusal, listing the reports a missing target had."""
    candidates = e.body.get("candidates")
    if candidates is not None:
        return {"error": e.detail, "reports": candidates}
    return await calls.error_result(deps, e)


@effects.tool(toolset, touches=frozenset())
async def list_reports(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List the project's reports, newest first, as slug, name, updated_at and
    heading (the text of the report's first markdown heading, or null).

    A slug from this list is what the other report tools take as `report`.
    """
    deps = ctx.deps
    try:
        listed = await calls.call(
            deps,
            turn_actions.list_reports_action,
            action="list_reports",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    return listed.model_dump(mode="json")


@effects.tool(
    toolset,
    touches=frozenset({"reports", "project-contents"}),
    part=ReportRefPart,
)
async def create_report(ctx: RunContext[TurnDeps], name: str) -> dict[str, Any]:
    """Create an empty report named `name`, when the user asks for a new report
    or agrees to one. Returns its slug, ref and `updated_at`; fill it with
    `edit_report` using that slug as `report`.
    """
    deps = ctx.deps
    try:
        created = await calls.call(
            deps,
            lambda db, access: turn_actions.create_report_action(db, access, name),
            action="create_report",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    return created.model_dump(mode="json")


@effects.tool(toolset, touches=frozenset())
async def read_report(
    ctx: RunContext[TurnDeps], report: str | None = None
) -> dict[str, Any]:
    """Read a report, its markdown and the `updated_at` token save_report needs
    to save over it.

    `report` is a slug from the on-screen line or `list_reports`; leave it out
    only for the focused report. With none focused and none named, ask the user.
    """
    deps = ctx.deps
    try:
        read = await calls.call(
            deps,
            lambda db, access: turn_actions.read_report_action(
                db, access, report, deps.focused_report_id
            ),
            action="read_report",
            write=False,
        )
    except CallRefusal as e:
        return await _refusal_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return read.model_dump(mode="json")


@effects.tool(
    toolset,
    touches=frozenset({"reports", "project-contents"}),
    part=ReportRefPart,
)
async def save_report(
    ctx: RunContext[TurnDeps],
    markdown: str,
    updated_at: str | None = None,
    report: str | None = None,
) -> dict[str, Any]:
    """Save a report's whole markdown, replacing it.

    `report` is a slug from the on-screen line or `list_reports`; leave it out
    only for the focused report. With none focused and none named, ask the user.
    The report is the user's: leave their prose alone and change only what was
    asked. To change a finding a run changed, offer a revision and edit only
    after a yes. A finding is a `###` headline, a gist of at most two
    sentences and one chart directive; never inline chart data or a table
    posed as a chart. A chart directive is the default for network data. For
    what the typed charts cannot draw, embed an image: a PNG, JPG, GIF or WebP
    file you wrote into the project directory with `run_python`, referenced by
    its project-relative path as `![caption](figures/<name>.png)`. Write
    figures under `figures/`. Never use an absolute filesystem path or `..`,
    and never use SVG, which a report does not display.

    Pass the `updated_at` token `read_report` or the previous save returned.
    A stale or missing token returns {"error": ..., "current": {...}} instead
    of overwriting the report. Merge your change into `current["markdown"]`
    and retry with `current["updated_at"]`.
    """
    deps = ctx.deps
    try:
        expected = _parse_timestamp(updated_at)
        saved = await calls.call(
            deps,
            lambda db, access: turn_actions.save_report_action(
                db,
                access,
                report,
                deps.focused_report_id,
                expected=expected,
                markdown=markdown,
            ),
            action="save_report",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.REPORT_CONFLICT:
            return {"error": e.detail, "current": e.body["report"]}
        return await _refusal_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return saved.model_dump(mode="json")


@effects.tool(
    toolset,
    touches=frozenset({"reports", "project-contents"}),
    part=ReportRefPart,
)
async def edit_report(
    ctx: RunContext[TurnDeps],
    old_string: str,
    new_string: str,
    report: str | None = None,
) -> dict[str, Any]:
    """Replace one snippet of a report with another.

    `report` is a slug from the on-screen line or `list_reports`; leave it out
    only for the focused report. With none focused and none named, ask the user.
    The report is the user's: leave their prose alone and change only what was
    asked. To change a finding a run changed, offer a revision and edit only
    after a yes. A finding is a `###` headline, a gist of at most two
    sentences and one chart directive; never inline chart data or a table
    posed as a chart. A chart directive is the default for network data. For
    what the typed charts cannot draw, embed an image: a PNG, JPG, GIF or WebP
    file you wrote into the project directory with `run_python`, referenced by
    its project-relative path as `![caption](figures/<name>.png)`. Write
    figures under `figures/`. Never use an absolute filesystem path or `..`,
    and never use SVG, which a report does not display.

    Quote `old_string` exactly from `read_report`'s markdown. It needs no
    `updated_at` token and applies to the report as it is now, so the user's
    saved edits survive. The snippet must be unique: a missing or repeated one
    returns {"error": ...}, so add surrounding context and retry. An empty
    `old_string` fills an empty report with `new_string`.
    """
    deps = ctx.deps
    try:
        edited = await calls.call(
            deps,
            lambda db, access: turn_actions.edit_report_action(
                db, access, report, deps.focused_report_id, old_string, new_string
            ),
            action="edit_report",
        )
    except CallRefusal as e:
        return await _refusal_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return edited.model_dump(mode="json")
