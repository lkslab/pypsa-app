"""Stand-ins for the services a tool calls, for tests of the tool's own glue.

A tool reaches a service through `agent.calls` on a real session and `Access`, so
a test seeds the rows (`tests.helpers.agent.deps_for`) and swaps only the
service function the tool names.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest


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
