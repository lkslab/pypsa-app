"""The charts family: chart creation from a typed definition, no exec needed.

`catalog` renders the family text's chart catalog from the definition variants;
the presets come from `services/charts/presets.py`.
"""

from typing import TYPE_CHECKING, Any
from uuid import uuid4

from annotated_types import MaxLen
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import ChartPart, ChartRef, ChartRefPart
from pypsa_app.backend.schemas.boards import PlacedEntry, PlaceItem, ScopeKind
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_MEMBERS,
    MAX_NETWORKS,
    ChartDefinition,
    ChartVariant,
)
from pypsa_app.backend.schemas.directive import definition_payload
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.agent import chart_readback
from pypsa_app.backend.services.charts.catalogue import ENTRIES
from pypsa_app.backend.services.charts.definition import source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.inputs.describe import describe_input
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.presets import presets_prose
from pypsa_app.backend.services.charts.render import render_chart_request
from pypsa_app.backend.services.charts.sample import row_sample
from recordstats import METRICS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="charts", max_retries=3)


def available(deps: TurnDeps) -> bool:
    """The chart tools show on every turn."""
    del deps
    return True


def catalog() -> str:
    """The chart catalog: one block per variant, then the limits every chart keeps.

    A block is `source: DESCRIPTION` with the networks bound, then one
    `- form: description` line per form flagged `needs time` and `facets`.
    The limits name `MAX_SERIES`, `MAX_PANELS`, `MAX_NETWORKS`, `MAX_MEMBERS` and
    the metrics `METRICS` marks non-additive.
    """
    intensive = ", ".join(
        sorted(name for name, spec in METRICS.items() if not spec.additive)
    )
    limits = (
        f"Limits: at most {MAX_SERIES} series, at most {MAX_PANELS} panels and "
        f"at most {MAX_NETWORKS} networks on one chart "
        f"({MAX_MEMBERS} members on compare); cannot be summed across "
        f"components: {intensive}."
    )
    return "\n\n".join([*(_variant_block(v) for v in CHART_VARIANTS), limits])


def _variant_block(variant: ChartVariant) -> str:
    field = "files" if "files" in variant.model_fields else "networks"
    noun = "file" if field == "files" else "network"
    (bound,) = (
        rule.max_length
        for rule in variant.model_fields[field].metadata
        if isinstance(rule, MaxLen)
    )
    verb = "binds" if field == "files" else "draws"
    count = f"one {noun}" if bound == 1 else f"up to {bound} {noun}s"
    lines = [f"{source_of(variant)}: {variant.DESCRIPTION} ({verb} {count})"]
    for form, rule in variant.FORMS.items():
        flags = [
            flag
            for flag, on in (
                ("needs time", rule.needs_time),
                ("facets", rule.facets),
                ("marks", rule.marks),
                ("lines", rule.lines),
            )
            if on
        ]
        flagged = f" [{', '.join(flags)}]" if flags else ""
        lines.append(f"- {form}: {rule.description}{flagged}")
    return "\n".join(lines)


def figures() -> str:
    """One `- <slug>: <title>. <role>` line per catalogue entry, in order."""
    return "\n".join(f"- {e.slug}: {e.title}. {e.role}" for e in ENTRIES)


instructions = family.instructions(
    toolset,
    available,
    catalog=catalog(),
    presets=presets_prose(),
    figures=figures(),
)


_FILE_HINTS = {
    "filling": (
        "A background fetch is bringing the file; call create_chart again shortly."
    ),
    "live": (
        "A run is live; wait for the run to finish, then call create_chart again."
    ),
}


def _file_state_result(refusal: CallRefusal) -> dict[str, Any]:
    """The result for an input file the hub cannot serve yet, with the next step."""
    state = refusal.body["state"]
    path = refusal.body["path"]
    if state == "remote":
        hint = f"Fetch the file first: fetch_files(['{path}']), then call again."
    else:
        hint = _FILE_HINTS.get(
            state, "The file is unavailable; explain that to the user."
        )
    return {"error": str(refusal), "state": state, "path": path, "hint": hint}


@effects.tool(toolset, touches=frozenset(), part=ChartPart)
async def create_chart(
    ctx: RunContext[TurnDeps], definition: ChartDefinition
) -> dict[str, Any]:
    """Validate and render a chart from its definition: a source, its form, its
    query and the networks it draws.

    `networks` are record paths from list_networks, in the order the chart
    draws them. `form` defaults to the source's own. A refusal names the field
    or rule to change; fix the definition and call again. Nothing is stored:
    the result's `directive` is the whole chart (source, form, networks,
    query), a `::chart{...}` line to paste as is into a finding or a message.
    To change the chart's content (source, form, query, networks), call again;
    the directive's own attributes are for the frame (title, subtitle,
    caption, credit, width) and a network path repair. `facet` splits a
    statistics chart into small multiples, one panel per value of `network` or
    a groupby column (the catalog states the panel cap), with x and series chosen
    per panel as usual. `fold` keeps the top n series by absolute total and sums
    the rest into one `Other` (additive metrics only), for balances with more
    series than the cap; the lint notes how many were folded. `marks` on a
    duration_curve draws a mean line and threshold shares, e.g.
    `{"mean": true, "above": [100]}`. The result also carries `title` and
    `lint`: the encoding the chart resolved to (x, series, series_count,
    points, unit) plus notes about anything collapsed. Read it to
    check the chart says what you intend before you quote it. The lint also
    carries the first rows the chart drew. `chart_id` names this chart in the
    chat.
    """
    try:
        rendered = await calls.acall(
            ctx.deps,
            lambda db, access: render_chart_request(db, access.project, definition),
            action="create_chart",
            write=False,
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    shown = rendered.model_dump(mode="json", include={"directive", "title", "lint"})
    shown["lint"]["sample"] = row_sample(rendered.data)
    return {
        **shown,
        "chart_id": ctx.tool_call_id or uuid4().hex,
        "definition": definition_payload(rendered.definition),
        "project_id": ctx.deps.project.project_id,
    }


@effects.tool(toolset, touches=frozenset())
async def describe_file(ctx: RunContext[TurnDeps], path: str) -> dict[str, Any]:
    """Describe one NetCDF, GeoTIFF, GeoJSON or CSV project file before drawing it.

    `path` is project-relative; the suffix picks the kind. A NetCDF file lists
    its variables (dims, shape, long_name, units), coordinate ranges and
    attributes; a GeoTIFF (`raster` kind) its bands, dtype, crs, width, height,
    pixel_size, bounds, bbox in lon/lat, nodata and, for an integer raster, its
    most frequent values with counts (`values`, `values_truncated`); a GeoJSON
    file its geometry types, feature count, property names, bbox and crs; a CSV
    file its columns with dtypes, row count and five sample rows. Call it
    before `create_chart` on a file, to read the names a query must use. A file
    the hub does not hold yet returns its `state` and a hint for the next step.
    """
    try:
        described = await calls.acall(
            ctx.deps,
            lambda db, access: describe_input(db, access.project, path),
            action="describe_file",
            write=False,
        )
    except CallRefusal as e:
        if "state" in e.body:
            return _file_state_result(e)
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return described.model_dump(mode="json")


@effects.tool(toolset, touches=frozenset({"boards"}), part=ChartRefPart)
async def place_charts(
    ctx: RunContext[TurnDeps],
    items: list[PlaceItem],
    network: str | None = None,
    run: str | None = None,
    map: bool = False,  # noqa: A002, FBT001, FBT002
    compare: str | None = None,
) -> dict[str, Any]:
    """Put figures on a board, where the user finds them again.

    The board is a network's, a run's, a run's Compare board or the
    project's map board.

    Give exactly one target. `network` is the record path from list_networks.
    `run` is a run's uuid: its Inputs board takes file-bound definitions only
    (as create_chart returns for a file), and a network's board refuses them.
    `compare` is a run's uuid too: its Compare board takes compare-source
    definitions only. Its entries are the `entry_id`s `get_run_status` lists
    under `compare`.
    `map=True` is the project's shared stack of file-bound grid and geometry
    layers and capacity maps of the project's networks, shown on the Map tab;
    it takes those definitions only.
    Each item is a definition or an entry. A definition item carries a
    `definition` (as for create_chart), an optional `caption`, and an optional
    `replace`: the entry id of a figure on the board to swap this one in for
    (on a network a catalogue slug or a uuid from describe_network; on a run
    the `entry_id` from `get_run_status`'s board). An entry item is
    `{"entry": <catalogue slug or entry id>}` and points at a figure already on
    the board: nothing is rendered or added, it answers `existing` true, and a
    hidden catalogue figure is shown again. A slug the catalogue does not draw
    for the network is refused with the reason, an unknown id is not found.
    A run's file may still be remote or arriving; the figure shows its state
    until the file lands. Placing a definition already on the board is a no-op
    that returns the existing entry with `existing` true. The batch is all or
    none: a refusal names the item to fix and nothing is placed. Each placed
    entry shows in chat as a card opening it on the board.
    """

    def place(
        db: "Session", access: "Access"
    ) -> tuple[ScopeKind, str, list[PlacedEntry]]:
        kind: ScopeKind
        match (network, run, compare, map):
            case (str(), None, None, False):
                kind, scope_id = "network", network
            case (None, str(), None, False):
                kind, scope_id = "run", str(calls.uuid_arg(run, "run"))
            case (None, None, str(), False):
                kind, scope_id = "compare", str(calls.uuid_arg(compare, "compare"))
            case (None, None, None, True):
                kind, scope_id = "map", str(ctx.deps.project.project_id)
            case _:
                msg = "give exactly one of network, run, compare and map"
                raise UnprocessableError(msg)
        placed = boards.place_charts(
            db, access, kind, scope_id, items, ctx.deps.message_id
        )
        return kind, scope_id, placed

    try:
        kind, scope_id, placed = await calls.call(
            ctx.deps, place, action="place_charts", write=True
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    project_id = ctx.deps.project.project_id
    return {
        "placed": [
            {
                "project_id": project_id,
                "scope_kind": kind,
                "scope_id": scope_id,
                **p.model_dump(mode="json"),
            }
            for p in placed
        ]
    }


@effects.tool(toolset, touches=frozenset())
async def read_chart(ctx: RunContext[TurnDeps], ref: ChartRef) -> dict[str, Any]:
    """Read back the definition of a chart already drawn, to change one thing
    and keep the rest.

    `ref` names the chart by its surface. `{"surface": "chat", "chart": <chart_id>}`
    is a chart of this chat, by the `chart_id` its create_chart result carried.
    `{"surface": "board", "board": <network|run|compare|map>, "scope": <network
    path or run uuid>, "entry": <slug or entry id>}` is a figure on a board
    (leave `scope` out for the map). `{"surface": "report", "report": <slug>,
    "chart": <n>}` is the n-th `::chart` line of a report, counted from 1 in
    document order, rows included. The result is the `definition`, its `frame`
    (title, caption and so on) and the `directive` line. A report chart also
    returns its stored `line`, to use as `old_string` in `edit_report`, and
    `updated_at`. To modify, send the whole definition again: create_chart for a
    chat chart, `place_charts` with `replace` for a board entry, `edit_report`
    for a report line. Check the returned title matches the chart you mean.
    """
    deps = ctx.deps
    try:
        return await calls.call(
            deps,
            lambda db, access: chart_readback.read_chart_action(
                db, access, deps.session_id, deps.focused_report_id, ref
            ),
            action="read_chart",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
