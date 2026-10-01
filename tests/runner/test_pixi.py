from __future__ import annotations

import re
from pathlib import Path

import pytest

from runner.pixi import PIXI_RELEASE_BASE, PIXI_VERSION

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"


def test_pin_matches_the_dockerfile():
    if not DOCKERFILE.exists():
        pytest.skip("no repository Dockerfile (installed wheel)")
    pins = re.findall(
        r"^ARG PIXI_VERSION=(\S+)\s*$", DOCKERFILE.read_text(), flags=re.MULTILINE
    )
    assert pins == [PIXI_VERSION]


def test_release_base_is_the_github_asset_host():
    assert PIXI_RELEASE_BASE == "https://github.com/prefix-dev/pixi/releases/download"
