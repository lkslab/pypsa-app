"""The networks family: listing the project's networks and their conversion state."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.directive import network_ref
from pypsa_app.backend.services.charts.profile import network_catalogue
from pypsa_app.backend.services.networks.records import require_network
from pypsa_app.backend.services.networks.scan import (
    list_networks as list_project_networks,
)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="networks")


def available(deps: TurnDeps) -> bool:
    """The network listing shows on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available)


@effects.tool(toolset, touches=frozenset())
async def list_networks(
    ctx: RunContext[TurnDeps],
) -> list[dict[str, Any]] | dict[str, Any]:
    """List the project's networks: path, name and conversion state.

    A network is identified by its project-relative record `path`; every
    network tool takes that path. Only `ready` entries can be queried, plotted
    or cited (they carry a `ref`). A `converting` entry is still being
    converted, a `failed` one carries its `error`. `run_id` names the run
    that produced it, when known.
    """
    try:
        listing = await calls.call(
            ctx.deps,
            lambda db, access: list_project_networks(db, access.project),
            action="list_networks",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    body = listing.model_dump(mode="json")
    result: list[dict[str, Any]] = []
    for entry in body["data"]:
        item = {k: entry[k] for k in ("path", "state", "name") if k in entry}
        for key in ("error", "run_id"):
            if entry.get(key) is not None:
                item[key] = entry[key]
        if entry["state"] == "ready":
            item["ref"] = network_ref(entry["path"])
        result.append(item)
    return result


@effects.tool(toolset, touches=frozenset())
async def describe_network(ctx: RunContext[TurnDeps], path: str) -> dict[str, Any]:
    """Describe one ready network: its profile and the charts it can draw.

    Answers composition questions without a query: solved or not, periods,
    horizon, snapshot step, bus carriers with their buses and load, storage,
    and the CO2 bus and limit. `entries` lists the catalogue charts; each
    carries either a `definition` or a `skipped` reason (e.g. `UNSOLVED`,
    `NO_LOAD`). Copy a definition into `create_chart` as is, or edit it
    first, to draw that chart.
    """
    try:
        catalogue = await calls.call(
            ctx.deps,
            lambda _db, access: network_catalogue(
                require_network(access.project, path), path
            ),
            action="describe_network",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return catalogue.model_dump(mode="json")
