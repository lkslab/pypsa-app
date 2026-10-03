"""The pixi version the app pins, and where its release assets are downloaded from.

Assets are named `pixi-<arch>-unknown-linux-musl.tar.gz` under `<base>/v<version>/`.

`PIXI_VERSION` is bumped by hand together with the root `Dockerfile`'s
`ARG PIXI_VERSION`, which `tests/runner/test_pixi.py` keeps equal.
"""

from __future__ import annotations

PIXI_VERSION = "0.81.0"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"
