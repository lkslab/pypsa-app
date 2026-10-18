"""The `runs` toolset: `add_backend`, which registers a cluster from an ssh alias.

It shows up only in local mode.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent.back_channel import back_channel
from pypsa_app.backend.agent.deps import TurnDeps

runs_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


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


@runs_toolset.tool(prepare=_local_mode_only)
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
