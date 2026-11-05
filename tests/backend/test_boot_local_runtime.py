"""Local boot wires the shared pixi env store into the in-process call surface."""

import asyncio
from pathlib import Path

import pytest

from pypsa_app.backend import boot
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override


async def test_local_exec_installs_envs_into_the_pixi_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "projects" / ".pixi"
    (tmp_path / "bin").mkdir()
    pixi = write_fake_pixi(tmp_path / "bin")
    settings_override(mode="local", pixi_path=str(pixi))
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


def test_local_exec_is_none_without_exec() -> None:
    settings_override(mode="server", exec_runtime="disabled")

    assert boot._local_exec() is None
