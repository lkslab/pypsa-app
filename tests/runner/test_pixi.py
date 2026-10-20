from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from runner.pixi import LOCK_FILES, PIXI_RELEASE_BASE, PIXI_VERSION, lock_hash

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


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_lock_hash_is_none_without_a_lockfile(tmp_path: Path):
    (tmp_path / "pixi.toml").write_text("x")
    assert lock_hash(tmp_path) is None


def test_lock_hash_skips_missing_manifests(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    listing = f"{_digest('lock')}  pixi.lock\n"
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_orders_by_lock_files(tmp_path: Path):
    for name in LOCK_FILES:
        (tmp_path / name).write_bytes(name.encode())
    listing = "".join(f"{_digest(n)}  {n}\n" for n in LOCK_FILES)
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_changes_with_a_manifest_edit(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    before = lock_hash(tmp_path)
    (tmp_path / "pixi.toml").write_text("[project]\n")
    assert lock_hash(tmp_path) != before
