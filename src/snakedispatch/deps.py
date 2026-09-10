"""FastAPI dependency wiring for the launcher.

One process serves one `ShellBackend`, built once by `create_app`'s lifespan
and stashed on `app.state.launcher`. `get_backend` is the only way a route
reaches it, so a route never touches `request.app.state` directly.
"""

from typing import TYPE_CHECKING

from fastapi import Request

if TYPE_CHECKING:
    from snakedispatch.backend import ShellBackend


def get_backend(request: Request) -> "ShellBackend":
    """The launcher's one `ShellBackend`, built at startup."""
    return request.app.state.launcher  # type: ignore[no-any-return]
