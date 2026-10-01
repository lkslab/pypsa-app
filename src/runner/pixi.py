"""The pixi version the app pins, and where its release assets are downloaded from.

`PIXI_VERSION` is one of two copies: the root `Dockerfile`'s `ARG PIXI_VERSION`
is the other, and `tests/runner/test_pixi.py` keeps them equal. Dependabot does
not bump Dockerfile `ARG`s, so both are bumped by hand together. The asset for a
version and target is `pixi_release_url`; the targets are
`x86_64-unknown-linux-musl` and `aarch64-unknown-linux-musl`, the naming
`pixi.sh/install.sh` resolves.
"""

from __future__ import annotations

PIXI_VERSION = "0.69.0"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"


def pixi_release_url(version: str, target: str) -> str:
    """Return the release tarball URL for a pixi `version` and Rust `target`."""
    return f"{PIXI_RELEASE_BASE}/v{version}/pixi-{target}.tar.gz"
