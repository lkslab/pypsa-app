"""The Findings tools: the floor every agent with a project shares.

Findings is the session's plots-only summary, a best-of of the charts the
chat produced that the user opens beside the chat and edits like any
report. The active agent keeps it current: a significant new figure goes
in the same turn it was drawn, unasked; a nicer version of a chart already
in Findings is swapped in once the user agrees, never kept beside the old
one. The back channel (`services/agent/findings.py`) owns the markdown;
these tools only carry a figure id, a headline, a gist and a note.
"""

from typing import Any

import httpx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps, back_channel_error, json_dict
from agent.deps import headers as _headers
from agent.project_tools import project_present

findings_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _request(
    deps: TurnDeps, method: str, path: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    try:
        response = await deps.http.request(
            method,
            f"{deps.app_base_url}/api/v1/agent/findings{path}",
            headers=_headers(deps),
            json=body,
        )
    except httpx.HTTPError as e:
        msg = f"Could not reach Findings: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(back_channel_error(response))
    return json_dict(response)


async def list_findings_impl(deps: TurnDeps) -> dict[str, Any]:
    return await _request(deps, "GET", "")


async def add_finding_impl(
    deps: TurnDeps,
    figure_id: str,
    headline: str,
    gist: str = "",
    note: str | None = None,
) -> dict[str, Any]:
    return await _request(
        deps,
        "POST",
        "/blocks",
        {"figure_id": figure_id, "headline": headline, "gist": gist, "note": note},
    )


async def replace_finding_impl(
    deps: TurnDeps,
    figure_id: str,
    new_figure_id: str | None = None,
    headline: str | None = None,
    gist: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    return await _request(
        deps,
        "PUT",
        f"/blocks/{figure_id}",
        {
            "new_figure_id": new_figure_id,
            "headline": headline,
            "gist": gist,
            "note": note,
        },
    )


async def remove_finding_impl(deps: TurnDeps, figure_id: str) -> dict[str, Any]:
    return await _request(deps, "DELETE", f"/blocks/{figure_id}")


@findings_toolset.tool(prepare=project_present)
async def list_findings(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """The blocks in Findings, in document order, each with its chart's
    figure_id, headline, gist and note. Call before replace_finding or
    remove_finding when unsure which id a block carries."""
    return await list_findings_impl(ctx.deps)


@findings_toolset.tool(prepare=project_present, retries=1)
async def add_finding(
    ctx: RunContext[TurnDeps],
    figure_id: str,
    headline: str,
    gist: str = "",
    note: str | None = None,
) -> dict[str, Any]:
    """Add a chart to Findings, the session's plots-only summary the user
    opens beside the chat.

    `headline` is the finding in plain words (under ten), `gist` one clause
    with the number behind it, `note` an optional softer sentence shown
    under the chart. Add a figure the turn produced when it is a finding:
    an analyst's charts, a `plot_network` chart, a toy figure that carries
    the point, a `create_figure` chart; do it in the same turn, unasked,
    and say so in one line. A quick look the user asked for in passing, or
    a chart superseded within the same turn, need not land. Refuses a
    figure already in Findings: use replace_finding.
    """
    return await add_finding_impl(ctx.deps, figure_id, headline, gist, note)


@findings_toolset.tool(prepare=project_present, retries=1)
async def replace_finding(
    ctx: RunContext[TurnDeps],
    figure_id: str,
    new_figure_id: str | None = None,
    headline: str | None = None,
    gist: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Swap the chart of a block, or reword it.

    When the user asked for a nicer or updated version of a chart that is
    in Findings, ask whether to swap it first; on yes pass the new figure's
    id as `new_figure_id` (same headline unless told otherwise). A redraw
    that kept the id already shows the new chart: pass no `new_figure_id`
    and change only the words if needed. A field left out keeps the block's
    current text. Findings never holds both versions.
    """
    return await replace_finding_impl(
        ctx.deps, figure_id, new_figure_id, headline, gist, note
    )


@findings_toolset.tool(prepare=project_present, retries=1)
async def remove_finding(ctx: RunContext[TurnDeps], figure_id: str) -> dict[str, Any]:
    """Take a chart out of Findings. Only what the user asks to drop, or a
    block you are replacing with a chart of a different kind."""
    return await remove_finding_impl(ctx.deps, figure_id)
