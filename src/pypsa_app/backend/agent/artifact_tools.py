"""Tools over the session's artifacts: specs.yaml, bundle.yaml.

Thin wrappers over the artifact services. A write or edit call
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

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.artifacts import ArtifactContent, ArtifactVerdict
from pypsa_app.backend.services.agent import artifacts

artifact_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def read_artifact_impl(deps: TurnDeps, name: str) -> dict[str, Any]:
    """Read a session artifact's current content."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, _access: ArtifactContent(
                name=name,
                content=artifacts.read_artifact(calls.session_of(db, deps), name),
            ),
            action="read_artifact",
            write=False,
        ),
    )


async def write_artifact_impl(
    deps: TurnDeps, name: str, content: str
) -> dict[str, Any]:
    """Write a session artifact's content and run its referee check."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: ArtifactVerdict(
                name=name,
                verdict=artifacts.write_artifact(
                    db, access, calls.session_of(db, deps), name, content
                ),
            ),
            action="write_artifact",
        ),
    )


async def edit_artifact_impl(
    deps: TurnDeps, name: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the unique occurrence of old_string in a session artifact."""
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: ArtifactVerdict(
                name=name,
                verdict=artifacts.edit_artifact(
                    db, access, calls.session_of(db, deps), name, old_string, new_string
                ),
            ),
            action="edit_artifact",
        ),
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
