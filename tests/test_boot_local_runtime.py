"""Local boot wires the shared pixi env store into the in-process call surface."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from pypsa_app.backend import boot
from tests.runner.fakes import write_fake_pixi


async def test_local_exec_installs_envs_into_the_pixi_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "projects" / ".pixi"
    (tmp_path / "bin").mkdir()
    pixi = write_fake_pixi(tmp_path / "bin")
    monkeypatch.setattr(
        boot, "settings", SimpleNamespace(exec_active=True, pixi_path=str(pixi))
    )
    monkeypatch.setattr(boot, "pixi_store_dir", lambda: store)
    workdir = tmp_path / "wf"
    workdir.mkdir()
    (workdir / "pixi.lock").write_text("version: 6\n")
    (workdir / "pixi.toml").write_text("[project]\nname = 'x'\n")

    surface = boot._local_exec()
    assert surface is not None
    ref = await surface.envs.ensure_env(str(workdir))

    manifest = Path(ref.manifest_path)
    assert manifest.is_relative_to(store)
    assert await asyncio.to_thread(manifest.is_file)


def test_local_exec_is_none_without_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boot, "settings", SimpleNamespace(exec_active=False))

    assert boot._local_exec() is None
