"""Local boot wires the shared pixi env store into the in-process call surface."""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend import boot
from pypsa_app.backend.agent.tree import TreeError
from pypsa_app.backend.services.execution.local import build_local_exec
from pypsa_app.backend.workdir.paths import pixi_store_dir
from tests.support.agent_llm import seed_agent_models
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override


async def test_local_exec_installs_envs_into_the_pixi_store(
    tmp_path: Path,
) -> None:
    (tmp_path / "bin").mkdir()
    pixi = write_fake_pixi(tmp_path / "bin")
    configured = settings_override(
        mode="local", pixi_path=str(pixi), data_dir=str(tmp_path / "data")
    )
    workdir = tmp_path / "wf"
    workdir.mkdir()
    (workdir / "pixi.lock").write_text("version: 6\n")
    (workdir / "pixi.toml").write_text("[project]\nname = 'x'\n")

    local_exec = build_local_exec(configured)
    ref = await local_exec.surface().envs.ensure_env(str(workdir))

    manifest = Path(ref.manifest_path)
    assert manifest.is_relative_to(pixi_store_dir())
    assert await asyncio.to_thread(manifest.is_file)


async def test_boot_refuses_a_subagent_model_outside_the_catalogue(
    engine_db: Session,
) -> None:
    seed_agent_models(engine_db, "good-model")
    settings_override(
        mode="server", agent_subagent_models={"diagnostician": "good-model"}
    )
    await boot._verify_subagent_models()

    settings_override(
        mode="server", agent_subagent_models={"diagnostician": "other-model"}
    )
    with pytest.raises(TreeError, match="other-model"):
        await boot._verify_subagent_models()


async def test_boot_refuses_an_unknown_subagent_name(engine_db: Session) -> None:
    seed_agent_models(engine_db, "good-model")
    settings_override(mode="server", agent_subagent_models={"nobody": "good-model"})

    with pytest.raises(TreeError, match="nobody"):
        await boot._verify_subagent_models()
