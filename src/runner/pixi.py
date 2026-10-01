"""The pixi version the app pins, and where its release assets are downloaded from.

`PIXI_VERSION` is bumped by hand together with the root `Dockerfile`'s
`ARG PIXI_VERSION`, which `tests/runner/test_pixi.py` keeps equal.
"""

from __future__ import annotations

PIXI_VERSION = "0.69.0"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"


def pixi_release_url(version: str, target: str) -> str:
    """Return the release tarball URL for a pixi `version` and Rust `target`."""
    return f"{PIXI_RELEASE_BASE}/v{version}/pixi-{target}.tar.gz"
