"""The project floor: networks, the workflow clone, files.

A `FunctionToolset` Bob's config lists as `project` (`agents/bob.md`).
`list_networks` reaches only the app's own back channel and shows on every
turn; `clone_workflow`, `list_workflow_configs` and `workflow_status` only
queue an app-owned Prefect clone or read a listing over it, so they need a
project but no exec config; `read_file` reads the checkout and waits for
both. Nothing here is held back by the study's stage: materializing the
checkout and reading its files are needed from the first scoping turn on.
The study skill brings its own tools (`promote_network`, `attach_figure`,
`show_assumptions`) beside this floor; the report tools
(the `core` toolset in `agent.tools`) sit next to it. `add_backend`
(local mode only, no project needed) also lives here so a cluster can be
registered before any study is loaded.
"""

from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.back_channel import back_channel
from agent.deps import TurnDeps
from agent.workdir import (
    clone_workflow_impl,
    list_networks_impl,
    list_workflow_configs_impl,
    monitor_impl,
    query_network_impl,
    read_file_impl,
    workflow_status_impl,
)
from agent_contract.knowledge import Model

project_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide a tool unless the turn has a project.

    The clone, config-listing and status tools only reach the app's own back
    channel (a queued Prefect git clone, a listing over it), so none needs
    an exec config to be safe to expose.
    """
    deps = ctx.deps
    return tool_def if deps.project is not None and deps.halt is None else None


async def workspace_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the checkout-reading tools unless the turn has an exec config
    and a project."""
    deps = ctx.deps
    active = (
        deps.halt is None and deps.exec_config is not None and deps.project is not None
    )
    return tool_def if active else None


@project_toolset.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the project's energy system networks.

    Each entry carries the network's id and name, whether it is solved (holds
    optimisation results), the run that produced it when a study run did,
    its snapshots (count, start, end, frequency), its bus carriers and the
    countries it covers.
    """
    return await list_networks_impl(ctx.deps)


@project_toolset.tool(prepare=project_present)
async def list_workflow_configs(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow.

    Reads the actual clone, so this is what to use to find a real configfile
    (e.g. config/test/config.validator.yaml) and to answer "what can I run
    here".
    """
    return await list_workflow_configs_impl(ctx.deps)


@project_toolset.tool(prepare=project_present)
async def clone_workflow(
    ctx: RunContext[TurnDeps],
    model: Model | None = None,
    url: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone a workflow into the project directory to work on.

    Pass `model` (a catalog model id, e.g. pypsa-eur) or `url` (an http(s)
    git URL), never both; omit both for the app's default workflow. The
    clone runs in the background under a monitor that wakes this session
    when it lands, so end your turn after calling it; {"status": "ready"}
    means the checkout already exists. Call this before reading or editing
    files when the checkout is not there yet.
    """
    return await clone_workflow_impl(ctx.deps, url, ref, model=model)


@project_toolset.tool(prepare=project_present)
async def workflow_status(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Where the project's workflow clone stands.

    Returns {"status": ...} with "cloning" while a clone runs, "ready" once the
    checkout exists, "failed" with the reason under "error" when the last clone
    attempt failed, or "absent" when none was requested. Call it to check on a
    clone clone_workflow queued, before reading files from the checkout.
    """
    return await workflow_status_impl(ctx.deps)


@project_toolset.tool(prepare=project_present)
async def monitor(
    ctx: RunContext[TurnDeps],
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Watch a run or background task and be woken when it settles.

    Arms a monitor on a run of this project or a task you queued, then halts
    the turn: tell the user what is running and end your reply, the session
    resumes on its own with the outcome. Never poll a status instead.
    `timeout` is seconds, capped by the app.
    """
    return await monitor_impl(ctx.deps, subject_id, timeout)


@project_toolset.tool(prepare=project_present)
async def query_network(
    ctx: RunContext[TurnDeps], network: str, sql: str
) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a network's record.

    Use it for raw attributes and topology: component tables, time series,
    which bus a unit sits on. For anything the `statistics` tool covers --
    capacities, costs, energy, curtailment, prices, revenue -- call that
    instead of aggregating by hand; both read the same record the report
    page draws from. The record holds no objective or solver status.
    network_metadata holds the network's n.meta, one row per top-level key
    with the value as JSON; filter by key and drill in with json_extract
    rather than selecting every row, since one value can run to tens of KB.
    Component tables are views named `static_<Component>` (`static_Bus`,
    `static_Generator`); `SHOW TABLES` lists every view, and an unknown name
    comes back as an error listing them. network is the network's id from
    list_networks.
    """
    return await query_network_impl(ctx.deps, network, sql)


# Rows of a statistics table the model sees; the back channel sends no more
# (`AGENT_ROWS`), and `total_rows` counts the rest.
STATISTICS_ROW_CAP = 200


def _statistics_body(
    networks: list[str],
    metric: str,
    options: dict[str, Any],
) -> dict[str, Any]:
    """The `StatisticsQuery` body, leaving out whatever the model left unset."""
    filter_keys = ("carrier", "bus_carrier", "at_port", "components")
    filters = {k: options[k] for k in filter_keys if options.get(k) is not None}
    body: dict[str, Any] = {"metric": metric, "networks": networks}
    if filters:
        body["filters"] = filters
    if options.get("groupby") is not None:
        body["groupby"] = options["groupby"]  # false keeps every asset
    body |= {
        key: value
        for key, value in options.items()
        if key not in {*filter_keys, "groupby"}
        and value is not None
        and value is not False
    }
    return body


def _statistics_view(table: dict[str, Any]) -> dict[str, Any]:
    """What the model sees of a statistics table: the first rows, in full."""
    columns: dict[str, list[Any]] = table["columns"]
    total: int = table["total_rows"]
    return {
        "metric": table["metric"],
        "unit": table["unit"],
        "columns": list(columns),
        "rows": [
            [columns[name][i] for name in columns]
            for i in range(min(len(columns.get("value", [])), STATISTICS_ROW_CAP))
        ],
        "total_rows": total,
        "truncated": total > STATISTICS_ROW_CAP,
    }


async def statistics_impl(
    deps: TurnDeps,
    networks: list[str],
    metric: str,
    **options: Any,
) -> dict[str, Any]:
    """Post a statistics query through the back channel, rows capped."""
    body = _statistics_body(networks, metric, options)
    result = await back_channel(deps, "POST", "/agent/statistics", json=body)
    if "error" in result:
        return result
    return _statistics_view(result)


@project_toolset.tool(prepare=project_present)
async def statistics(  # noqa: PLR0913 - one parameter per query option
    ctx: RunContext[TurnDeps],
    networks: list[str],
    metric: str,
    *,
    groupby: list[str] | Literal[False] | None = None,
    carrier: str | list[str] | None = None,
    bus_carrier: str | list[str] | None = None,
    at_port: int | list[int] | str | None = None,
    components: list[str] | None = None,
    groupby_time: str | None = None,
    step: str | None = None,
    storage: bool = False,
    cost_types: list[str] | None = None,
    direction: str | None = None,
    weighting: str | None = None,
) -> dict[str, Any]:
    """Compute an energy system statistic over one or several networks.

    The same engine as pypsa's n.statistics, with snapshot and period
    weightings applied, so quote it instead of summing by hand. networks are
    ids from list_networks (all in this project). Returns metric, unit,
    columns, rows (the first 200), total_rows and truncated; narrow with
    groupby or filters when truncated is true.

    metric is one of: system_cost, capex, installed_capex, expanded_capex,
    overnight_cost, fom, optimal_capacity, installed_capacity,
    expanded_capacity, opex, supply, withdrawal, transmission,
    energy_balance, curtailment, capacity_factor, revenue, market_value,
    prices.

    groupby names the grouping columns from bus, bus_carrier, carrier,
    country, location, name, sector, unit; omit it for the metric's default
    (usually carrier) and pass false to keep every asset. carrier,
    bus_carrier, at_port (a port number or "all") and components filter the
    assets. groupby_time is "sum", "mean" or "none" (one row per snapshot)
    and step is "M", "W", "D" or "snapshot"; neither applies to the capacity,
    capex, fom and overnight cost metrics. storage (capacity metrics), cost_types (opex,
    system_cost), direction (energy_balance: supply, withdrawal or both;
    revenue: input, output or both) and weighting (prices: "load" or
    "time") only apply to the metrics named. A refused option surfaces as a
    retry naming it.
    """
    return await statistics_impl(
        ctx.deps,
        networks,
        metric,
        groupby=groupby,
        carrier=carrier,
        bus_carrier=bus_carrier,
        at_port=at_port,
        components=components,
        groupby_time=groupby_time,
        step=step,
        storage=storage,
        cost_types=cost_types,
        direction=direction,
        weighting=weighting,
    )


@project_toolset.tool(prepare=workspace_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


async def _local_mode_only(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide `add_backend` unless the turn runs in local mode."""
    return tool_def if ctx.deps.local_mode else None


async def add_backend_impl(
    deps: TurnDeps,
    alias: str,
    name: str | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    """Register `alias` through the app's back channel."""
    return await back_channel(
        deps,
        "POST",
        "/agent/backends",
        json={"alias": alias, "name": name, "remote_root": remote_root},
    )


@project_toolset.tool(prepare=_local_mode_only)
async def add_backend(
    ctx: RunContext[TurnDeps],
    alias: str,
    name: str | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    """Register a Slurm cluster as a run backend from its ssh alias.

    `alias` must already work as `ssh <alias>` from this machine, with the
    user's own ssh config, key or agent. The app probes ssh and `sinfo`,
    appends the entry to backends.yaml and makes the backend runnable at
    once by `name`, which defaults to the alias.

    Before calling, ask whether the cluster home is quota-limited. When it is,
    pass `remote_root` as a scratch path (absolute or `~/`-rooted); otherwise
    leave it unset. On `{"error": ...}` nothing was written: relay the message,
    and when it mentions host key verification tell the user to run
    `ssh <alias>` once by hand, then retry. When `profile_found` is false,
    show `profile_hint` verbatim as the starter Snakemake profile to create on
    the cluster before the first run; when true, say the profile was found.
    """
    return await add_backend_impl(ctx.deps, alias, name, remote_root)
