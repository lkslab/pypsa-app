"""Tools over the artifact back-channel: specs.yaml, bundle.yaml.

Thin wrappers over the three artifact routes (task 5). A write or edit call
returns the referee's verdict for the file the model just changed, a list of
pass/warn/fail/skip findings. Any finding at level fail ([FAIL]) must be
fixed before the artifact is considered done. Warn findings are advisory.

Visible only to an agent whose context-tree config names the `artifact`
toolset (today just study), independent of exec being enabled, so artifacts
work in server mode with code execution off. Gated solely through
`tools.TOOLSETS`' `_visible` filter, not a prepare hook of its own.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent.back_channel import back_channel
from pypsa_app.backend.agent.deps import TurnDeps

artifact_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def read_artifact_impl(deps: TurnDeps, name: str) -> dict[str, Any]:
    """Read a session artifact's current content through the back-channel."""
    return await back_channel(deps, "GET", f"/agent/artifacts/{name}")


async def write_artifact_impl(
    deps: TurnDeps, name: str, content: str
) -> dict[str, Any]:
    """Write a session artifact's content and run its referee check."""
    return await back_channel(
        deps, "PUT", f"/agent/artifacts/{name}", json={"content": content}
    )


async def edit_artifact_impl(
    deps: TurnDeps, name: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the unique occurrence of old_string in a session artifact."""
    return await back_channel(
        deps,
        "POST",
        f"/agent/artifacts/{name}/edit",
        json={"old_string": old_string, "new_string": new_string},
    )


@artifact_toolset.tool
async def read_artifact(ctx: RunContext[TurnDeps], name: str) -> dict[str, Any]:
    """Read a tracked artifact: specs.yaml or bundle.yaml.

    specs.yaml scaffolds itself on first read. bundle.yaml
    does not exist until the first write_artifact call.
    """
    return await read_artifact_impl(ctx.deps, name)


@artifact_toolset.tool
async def write_artifact(
    ctx: RunContext[TurnDeps], name: str, content: str
) -> dict[str, Any]:
    """Write one of the session's tracked artifacts and run its referee check.

    Returns a verdict of pass/warn/fail/skip findings. Any finding at level
    fail ([FAIL]) must be fixed before moving on. The write persists even
    when the verdict fails, so fix it with a follow-up edit_artifact call.
    """
    return await write_artifact_impl(ctx.deps, name, content)


@artifact_toolset.tool
async def edit_artifact(
    ctx: RunContext[TurnDeps], name: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a tracked artifact.

    Runs the same referee check as write_artifact. Any finding at level fail
    ([FAIL]) in the returned verdict must be fixed before moving on.
    """
    return await edit_artifact_impl(ctx.deps, name, old_string, new_string)
