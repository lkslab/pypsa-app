from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

from runner.errors import EnvInstallError
from runner.pixi import (
    LOCK_FILES,
    PIXI_RELEASE_BASE,
    PIXI_VERSION,
    lock_hash,
    read_env,
)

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
        (tmp_path / name).write_text(f"# {name}\n")
    listing = "".join(f"{_digest(f'# {n}\n')}  {n}\n" for n in LOCK_FILES)
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_changes_with_a_manifest_edit(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    before = lock_hash(tmp_path)
    (tmp_path / "pixi.toml").write_text("[project]\n")
    assert lock_hash(tmp_path) != before


def _vendored(workdir: Path, path: str = "vendor/x") -> Path:
    (workdir / "pixi.lock").write_text("lock")
    (workdir / "pixi.toml").write_text(
        f'[workspace]\nname = "w"\n\n[pypi-dependencies]\nx = {{ path = "{path}" }}\n'
    )
    return workdir / "vendor" / "x"


def test_read_env_lists_the_files_of_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    (plugin / "src" / "__pycache__").mkdir(parents=True)
    (plugin / "src" / "__pycache__" / "m.pyc").write_bytes(b"pyc")
    (plugin / ".git").mkdir()
    (plugin / ".git" / "HEAD").write_text("ref")
    (plugin / "src" / "m.py").write_text("x = 1\n")
    (plugin / "pyproject.toml").write_text("[project]\nname = 'x'\n")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pixi.toml",
        "vendor/x/pyproject.toml",
        "vendor/x/src/m.py",
    ]


def test_read_env_reads_features_targets_and_pyproject(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pixi.feature.f.target.linux-64.dependencies]\n"
        'a = { path = "a" }\n'
        "[tool.pixi.target.osx-arm64.pypi-dependencies]\n"
        'b = { path = "b.whl" }\n'
    )
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_text("a")
    (tmp_path / "b.whl").write_bytes(b"wheel")

    assert [f.name for f in read_env(tmp_path).files] == [
        "pixi.lock",
        "pyproject.toml",
        "a/f",
        "b.whl",
    ]


def test_lock_hash_changes_with_a_vendored_file(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    (plugin / "m.py").write_text("x = 1\n")
    before = lock_hash(tmp_path)
    (plugin / "m.py").write_text("x = 2\n")
    assert lock_hash(tmp_path) != before


@pytest.mark.parametrize("path", ["/etc", "../outside", "vendor/../../outside"])
def test_read_env_refuses_a_path_outside_the_workdir(tmp_path: Path, path: str):
    workdir = tmp_path / "w"
    workdir.mkdir()
    (tmp_path / "outside").mkdir()
    _vendored(workdir, path)

    with pytest.raises(EnvInstallError, match="refusing"):
        read_env(workdir)


def test_read_env_refuses_a_symlink_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    secret = tmp_path / "secret"
    secret.write_text("key")
    (plugin / "leak").symlink_to(secret)

    with pytest.raises(EnvInstallError, match=r"vendor/x/leak.*symlink"):
        read_env(tmp_path)


def test_read_env_refuses_a_symlinked_directory_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    (plugin / "m.py").write_text("x = 1\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("key")
    (plugin / "lib").symlink_to(elsewhere)

    with pytest.raises(
        EnvInstallError,
        match=r"vendor/x/lib in the workflow is a symlink; refusing to install from it",
    ):
        read_env(tmp_path)


@pytest.mark.parametrize("name", [".venv", ".pixi", "__pycache__"])
def test_read_env_ignores_a_symlinked_skipped_directory(tmp_path: Path, name: str):
    plugin = _vendored(tmp_path)
    (plugin / "src").mkdir(parents=True)
    (plugin / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    (plugin / "src" / "m.py").write_text("x = 1\n")
    baseline = read_env(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "f").write_text("outside")
    (plugin / name).symlink_to(elsewhere)
    (plugin / "src" / name).symlink_to(elsewhere)

    snapshot = read_env(tmp_path)

    assert [f.name for f in snapshot.files] == [f.name for f in baseline.files]
    assert snapshot.digest == baseline.digest


def test_read_env_ships_nothing_more_for_the_workdir_itself(tmp_path: Path):
    _vendored(tmp_path, ".")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "out.nc").write_bytes(b"nc")

    assert [f.name for f in read_env(tmp_path).files] == ["pixi.lock", "pixi.toml"]


def test_read_env_refuses_a_symlink_inside_the_dependency_path(tmp_path: Path):
    _vendored(tmp_path, "link/x")
    (tmp_path / "vendor" / "x").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "vendor")

    with pytest.raises(EnvInstallError, match="symlink"):
        read_env(tmp_path)


def test_read_env_refuses_a_fifo_in_a_path_dependency(tmp_path: Path):
    plugin = _vendored(tmp_path)
    plugin.mkdir(parents=True)
    os.mkfifo(plugin / "pipe")

    with pytest.raises(EnvInstallError, match="not a regular file"):
        read_env(tmp_path)


def test_lock_hash_refuses_an_unparsable_manifest(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pixi.toml").write_text("[workspace\n")

    with pytest.raises(EnvInstallError, match=r"pixi\.toml.*TOML"):
        lock_hash(tmp_path)


def test_digest_matches_the_listing_formula(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock\xff")
    (tmp_path / "pixi.toml").write_text(
        '[pypi-dependencies]\nx = { path = "vendor/x.whl" }\n'
    )
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "x.whl").write_bytes(b"wheel")

    names = ["pixi.lock", "pixi.toml", "vendor/x.whl"]
    listing = "".join(
        f"{hashlib.sha256((tmp_path / n).read_bytes()).hexdigest()}  {n}\n"
        for n in names
    )

    assert lock_hash(tmp_path) == hashlib.sha256(listing.encode()).hexdigest()


def test_manifest_is_pyproject_without_a_pixi_toml(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pyproject.toml").write_text("[tool.pixi]\n")

    snap = read_env(tmp_path)

    assert snap is not None
    assert snap.manifest == "pyproject.toml"


def test_manifest_is_pixi_toml_when_present(tmp_path: Path):
    (tmp_path / "pixi.lock").write_text("lock")
    (tmp_path / "pixi.toml").write_text("")
    (tmp_path / "pyproject.toml").write_text("")

    snap = read_env(tmp_path)

    assert snap is not None
    assert snap.manifest == "pixi.toml"
