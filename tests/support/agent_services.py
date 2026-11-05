"""Stand-ins for the services a tool calls, for tests of the tool's own glue.

A tool reaches a service through `agent.calls` on a real session and `Access`, so
a test seeds the rows (`tests.support.agent.deps_for`) and swaps only the
service function the tool names.
"""

from __future__ import annotations

import inspect
import uuid
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.agent import calls
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import AgentLiveRunResponse

if TYPE_CHECKING:
    import pytest

LIVE_ID = "22222222-2222-2222-2222-222222222222"
STARTED = "2026-01-01T00:00:00"


class Stub:
    """The calls a stubbed service received, as `(args, kwargs)` pairs."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    @property
    def called(self) -> bool:
        return bool(self.calls)

    @property
    def kwargs(self) -> dict[str, Any]:
        """The keyword arguments of the last call."""
        return self.calls[-1][1]

    @property
    def args(self) -> tuple[Any, ...]:
        """The positional arguments of the last call."""
        return self.calls[-1][0]


def stub_service(
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    name: str,
    *,
    returns: Any = None,
    raises: BaseException | None = None,
) -> Stub:
    """Replace ``module.name`` with a function that records its call and returns
    ``returns`` (or raises ``raises``), async when the original is."""
    stub = Stub()
    original = getattr(module, name)

    def record(*args: Any, **kwargs: Any) -> Any:
        stub.calls.append((args, kwargs))
        if raises is not None:
            raise raises
        return returns

    if inspect.iscoroutinefunction(original):

        async def fake(*args: Any, **kwargs: Any) -> Any:
            return record(*args, **kwargs)

    else:
        fake = record

    monkeypatch.setattr(module, name, fake)
    return stub


def stub_workflow(monkeypatch: pytest.MonkeyPatch, **fields: object):
    return stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        returns=WorkflowStatusResponse(**fields),
    )


def stub_live_run(monkeypatch: pytest.MonkeyPatch, *, cancellable: bool | None):
    """The live run the write guard sees: none when ``cancellable`` is None."""
    response = (
        AgentLiveRunResponse(run_id=None, status=None, name=None, cancellable=False)
        if cancellable is None
        else AgentLiveRunResponse(
            run_id=uuid.UUID(LIVE_ID),
            status="RUNNING",
            name="base",
            cancellable=cancellable,
        )
    )
    return stub_service(monkeypatch, turn_actions, "session_live_run", returns=response)
