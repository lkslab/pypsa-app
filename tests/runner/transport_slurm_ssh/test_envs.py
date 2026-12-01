"""`RemoteEnvStore` over the fake `ssh`/Slurm shims: install, lock and bootstrap."""

from __future__ import annotations

import asyncio
import io
import os
import shutil
import subprocess
import tarfile
import time
from typing import TYPE_CHECKING

import pytest

from runner.errors import (
    EnvBusyError,
    EnvInstallError,
    NoLockfileError,
    TransportError,
)
from runner.pixi import PIXI_VERSION, lock_hash, read_env
from runner.transports import slurm_envs
from runner.transports.slurm_envs import (
    REASON_PIXI_BOOTSTRAP_FAILED,
    RemoteEnvStore,
    install_srun_args,
)
from runner.transports.slurm_ssh import ProfileError, ProfileResources
from tests.support.slurm_shim import write_slurm_profile
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.transports.slurm_ssh import SlurmSshTransport
    from tests.runner.transport_slurm_ssh.helpers import EnvRig

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


needs_download_tools = pytest.mark.skipif(
    shutil.which("curl") is None or shutil.which("tar") is None,
    reason="curl and tar are required",
)


def _ssh_calls(rig: EnvRig) -> list[str]:
    return [x for x in rig.calls.read_text().splitlines() if x.startswith("ssh ")]


async def test_ensure_env_first_install_runs_one_srun_and_marks_ready(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()

    ref = await make_envs().ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert "--partition=std" in call
    assert "--account=acct" in call
    cache = f"{rig.remote_root}/.cache/pixi"
    assert f"PIXI_CACHE_DIR={cache}" in call
    assert "install --locked" in rig.argv_log.read_text().splitlines()
    assert f"INSTALL_PWD={rig.env_dir}" in rig.argv_log.read_text().splitlines()
    assert (rig.env_dir / "ready").read_text() == rig.hash
    assert (rig.env_dir / "pixi.lock").read_text() == "version: 6\n"
    assert ref.hash == rig.hash
    assert ref.manifest_path == str(rig.env_dir / "pyproject.toml")
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_names_pixi_toml_when_the_workdir_has_one(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.workdir / "pixi.toml").write_text("[project]\n")
    rig.hash = lock_hash(rig.workdir)

    ref = await make_envs().ensure_env(str(rig.workdir))

    assert ref.manifest_path == f"{rig.remote_root}/envs/{rig.hash}/pixi.toml"


async def test_ensure_env_ships_a_path_dependency_tree(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.workdir / "pixi.toml").write_text(
        "[workspace]\nname = 'w'\n[pypi-dependencies]\nx = { path = 'vendor/x' }\n"
    )
    plugin = rig.workdir / "vendor" / "x" / "src"
    plugin.mkdir(parents=True)
    (plugin / "m.py").write_text("x = 1\n")
    rig.hash = lock_hash(rig.workdir)

    ref = await make_envs().ensure_env(str(rig.workdir))

    env_dir = rig.remote_root / "envs" / ref.hash
    assert (env_dir / "vendor" / "x" / "src" / "m.py").read_text() == "x = 1\n"
    assert (env_dir / "pixi.lock").read_text() == "version: 6\n"


async def test_ensure_env_second_call_makes_no_srun(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    envs = make_envs()

    first = await envs.ensure_env(str(rig.workdir))
    second = await envs.ensure_env(str(rig.workdir))

    assert first == second
    assert len(rig.sruns) == 1


async def test_ensure_env_on_a_ready_env_costs_one_ssh_command(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    envs = make_envs()
    await envs.ensure_env(str(rig.workdir))
    before = len(_ssh_calls(rig))

    await envs.ensure_env(str(rig.workdir))

    (added,) = _ssh_calls(rig)[before:]
    assert "snakemake/" not in added
    assert not added.startswith("ssh PIXI=")


async def test_ensure_env_a_fresh_store_over_the_same_transport_probes_again(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    transport = make_transport()
    await RemoteEnvStore(transport).ensure_env(str(rig.workdir))
    before = len(_ssh_calls(rig))

    await RemoteEnvStore(transport).ensure_env(str(rig.workdir))

    added = _ssh_calls(rig)[before:]
    assert len([c for c in added if "snakemake/" in c]) == 1
    assert len([c for c in added if c.startswith("ssh PIXI=")]) == 1


async def test_ensure_env_retries_a_bootstrap_after_a_transport_failure(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    transport = make_transport()
    envs = RemoteEnvStore(transport)
    real = transport._session.run
    failed: list[str] = []

    async def run(command: str, **kwargs: object) -> object:
        if "WANT_VERSION" in command and not failed:
            failed.append(command)
            msg = "ssh timed out after 600s"
            raise TransportError(msg)
        return await real(command, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(transport._session, "run", run)

    with pytest.raises(TransportError, match="ssh timed out"):
        await envs.ensure_env(str(rig.workdir))
    before = len(_ssh_calls(rig))

    await envs.ensure_env(str(rig.workdir))

    added = _ssh_calls(rig)[before:]
    assert len([c for c in added if c.startswith("ssh PIXI=")]) == 1
    assert (rig.env_dir / "ready").exists()


async def test_ensure_env_resolves_a_profile_that_appears_after_a_miss(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    envs = make_envs(profile="late")

    with pytest.raises(ProfileError):
        await envs.ensure_env(str(rig.workdir))
    assert rig.sruns == []

    write_slurm_profile(rig.tmp / "xdg", name="late")
    await envs.ensure_env(str(rig.workdir))

    assert len(rig.sruns) == 1


async def test_ensure_env_a_different_lock_installs_beside_the_first(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    envs = make_envs()
    first = await envs.ensure_env(str(rig.workdir))
    (rig.workdir / "pixi.lock").write_text("version: 7\n")

    second = await envs.ensure_env(str(rig.workdir))

    assert first.hash != second.hash
    assert len(rig.sruns) == 2
    assert (rig.remote_root / "envs" / first.hash / "ready").exists()
    assert (rig.remote_root / "envs" / second.hash / "ready").exists()


async def test_ensure_env_waits_for_another_writers_ready(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_envs.POLL_INTERVAL", 0.1)
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)

    envs = make_envs()
    refused: list[str] = []
    take_lock = envs._take_lock

    async def spy(lock_path: str, token: str) -> bool:
        taken = await take_lock(lock_path, token)
        if not taken:
            refused.append(lock_path)
        return taken

    envs._take_lock = spy  # type: ignore[method-assign]

    async def finish_elsewhere() -> None:
        await async_wait_for(lambda: refused or None, timeout=10.0, interval=0.05)
        rig.env_dir.mkdir(parents=True)
        (rig.env_dir / "ready").write_text(str(rig.hash))

    other = asyncio.create_task(finish_elsewhere())
    ref = await envs.ensure_env(str(rig.workdir))
    await other

    assert ref.hash == rig.hash
    assert rig.sruns == []
    assert lock.is_dir()


async def test_ensure_env_ships_the_bytes_it_hashed_when_the_lock_changes(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    original = (rig.workdir / "pixi.lock").read_bytes()
    envs = make_envs()
    take_lock = envs._take_lock

    async def rewriting(lock_path: str, token: str) -> bool:
        (rig.workdir / "pixi.lock").write_text("version: 99\n")
        return await take_lock(lock_path, token)

    envs._take_lock = rewriting  # type: ignore[method-assign]

    ref = await envs.ensure_env(str(rig.workdir))

    assert ref.hash == rig.hash
    assert (rig.remote_root / "envs" / ref.hash / "pixi.lock").read_bytes() == original
    assert (rig.env_dir / "ready").read_text() == ref.hash


async def test_ensure_env_reclaims_a_lock_older_than_the_deadline(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_envs.POLL_INTERVAL", 0.1)
    monkeypatch.setattr("runner.transports.slurm_envs.DEADLINE_GRACE", 0)
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)
    os.utime(lock, (1, 1))

    await make_envs(install_timeout=5).ensure_env(str(rig.workdir))

    assert len(rig.sruns) == 1
    assert (rig.env_dir / "ready").exists()
    assert not lock.exists()


async def test_ensure_env_a_held_lock_past_the_deadline_raises(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_envs.POLL_INTERVAL", 0.05)
    monkeypatch.setattr("runner.transports.slurm_envs.DEADLINE_GRACE", 0.3)
    (rig.remote_root / "envs" / f"{rig.hash}.lock").mkdir(parents=True)
    envs = make_envs(install_timeout=0)

    async def fresh(_path: str) -> float:
        return 0.0

    monkeypatch.setattr(envs._transport, "remote_age", fresh)

    with pytest.raises(EnvBusyError, match="did not finish in time"):
        await envs.ensure_env(str(rig.workdir))

    assert rig.sruns == []


async def test_ensure_env_failed_install_names_the_exit_and_leaves_nothing(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\necho boom-tail >&2\nexit 3\n")

    with caplog.at_level("WARNING"), pytest.raises(EnvInstallError) as info:
        await make_envs().ensure_env(str(rig.workdir))

    assert str(info.value) == (
        "pixi install --locked failed for the workflow environment (exit 3)"
    )
    assert "boom-tail" in caplog.text

    assert not rig.env_dir.exists()
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_timed_out_install_names_the_timeout(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\nexec sleep 5\n")

    with pytest.raises(EnvInstallError, match=r"timed out after 1 s\)$"):
        await make_envs(install_timeout=1).ensure_env(str(rig.workdir))

    assert not rig.env_dir.exists()
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_without_a_lockfile_raises(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.workdir / "pixi.lock").unlink()

    with pytest.raises(NoLockfileError):
        await make_envs().ensure_env(str(rig.workdir))

    assert rig.sruns == []


async def test_ensure_env_refuses_a_symlinked_lock(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig, tmp_path: Path
) -> None:
    rig.place_pixi()
    target = tmp_path / "elsewhere.lock"
    target.write_text("secret\n")
    (rig.workdir / "pixi.lock").unlink()
    (rig.workdir / "pixi.lock").symlink_to(target)

    with pytest.raises(EnvInstallError, match="symlink"):
        await make_envs().ensure_env(str(rig.workdir))

    assert rig.sruns == []


@needs_download_tools
async def test_ensure_env_downloads_a_missing_pixi(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    base = rig.publish_tarball()

    await make_envs(release_base=base).ensure_env(str(rig.workdir))

    binary = rig.remote_root / ".pixi" / "bin" / "pixi"
    assert binary.stat().st_mode & 0o111
    assert list(binary.parent.iterdir()) == [binary]
    assert (rig.env_dir / "ready").exists()


@needs_download_tools
async def test_ensure_env_redownloads_a_wrong_pixi_version(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi(version="0.1.0")
    base = rig.publish_tarball()

    await make_envs(release_base=base).ensure_env(str(rig.workdir))

    version = await asyncio.to_thread(
        subprocess.run,
        [str(rig.remote_root / ".pixi" / "bin" / "pixi"), "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert version.stdout.strip() == f"pixi {PIXI_VERSION}"


@needs_download_tools
async def test_ensure_env_a_404_download_raises_with_the_version(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi(version="0.1.0")

    with pytest.raises(EnvInstallError) as info:
        await make_envs(release_base=f"file://{rig.tmp / 'none'}").ensure_env(
            str(rig.workdir)
        )

    assert str(info.value) == REASON_PIXI_BOOTSTRAP_FAILED.format(version=PIXI_VERSION)
    assert rig.sruns == []
    assert not rig.argv_log.exists()


async def test_ensure_env_a_configured_cache_dir_wins(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig, tmp_path: Path
) -> None:
    rig.place_pixi()
    cache = tmp_path / "cache"

    await make_envs(pixi_cache_dir=str(cache)).ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert f"PIXI_CACHE_DIR={cache}" in call
    assert cache.is_dir()


async def test_ensure_env_a_missing_profile_raises_before_any_srun(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()

    with pytest.raises(ProfileError):
        await make_envs(profile="absent").ensure_env(str(rig.workdir))

    assert rig.sruns == []
    assert not rig.env_dir.exists()


async def test_ensure_env_bounds_the_remote_install_with_timeout(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()

    await make_envs(install_timeout=7).ensure_env(str(rig.workdir))

    assert any("timeout --kill-after=30 7 srun " in call for call in _ssh_calls(rig))


async def test_ensure_env_a_remote_timeout_exit_names_the_timeout(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\nexit 124\n")

    with pytest.raises(EnvInstallError, match=r"timed out after 3 s\)$"):
        await make_envs(install_timeout=3).ensure_env(str(rig.workdir))

    assert not rig.env_dir.exists()


async def test_ensure_env_a_sigkilled_install_is_not_reported_as_a_timeout(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\nexit 137\n")

    with pytest.raises(EnvInstallError, match=r"\(exit 137\)") as excinfo:
        await make_envs(install_timeout=3).ensure_env(str(rig.workdir))

    assert "timed out" not in str(excinfo.value)


async def test_ensure_env_an_ssh_failure_mid_install_is_not_a_timeout(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text(
        "#!/bin/bash\necho 'Connection timed out' >&2\nexit 255\n"
    )

    with pytest.raises(TransportError, match="Connection timed out"):
        await make_envs().ensure_env(str(rig.workdir))

    assert not rig.env_dir.exists()
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_stale_reclaim_is_one_atomic_command(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_envs.POLL_INTERVAL", 0.1)
    monkeypatch.setattr("runner.transports.slurm_envs.DEADLINE_GRACE", 0)
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)
    os.utime(lock, (1, 1))

    await make_envs(install_timeout=5).ensure_env(str(rig.workdir))

    (reclaim,) = [c for c in _ssh_calls(rig) if ".stale." in c]
    assert "stat -c %Y" in reclaim
    assert " mv " in reclaim


async def test_reclaim_leaves_a_fresh_lock_and_takes_a_stale_one(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    envs = make_envs()
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)

    assert not await envs._reclaim_stale(str(lock), 60, "tok")
    assert lock.is_dir()

    os.utime(lock, (1, 1))
    assert await envs._reclaim_stale(str(lock), 60, "tok")
    assert not lock.exists()
    assert not list(lock.parent.glob("*.stale.*"))


async def test_ensure_env_a_holder_that_lost_its_lock_touches_nothing(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    (shim_dir / "srun").write_text(
        f"#!/bin/bash\nprintf intruder > {lock}/owner\nexit 0\n"
    )

    with pytest.raises(EnvBusyError, match="lock"):
        await make_envs().ensure_env(str(rig.workdir))

    assert (lock / "owner").read_text() == "intruder"
    assert not (rig.env_dir / "ready").exists()


async def test_ensure_env_a_lost_lock_is_not_released_by_the_old_holder(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    (shim_dir / "srun").write_text(
        f"#!/bin/bash\nprintf intruder > {lock}/owner\nexit 3\n"
    )

    with pytest.raises(EnvInstallError, match="exit 3"):
        await make_envs().ensure_env(str(rig.workdir))

    assert lock.is_dir()
    assert rig.env_dir.is_dir()


async def test_ensure_env_sends_lock_files_byte_for_byte(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    data = b"version: 6\r\nname: x\xe9\xff\r\n"
    (rig.workdir / "pixi.lock").write_bytes(data)
    rig.hash = lock_hash(rig.workdir)
    rig.env_dir = rig.remote_root / "envs" / str(rig.hash)

    await make_envs().ensure_env(str(rig.workdir))

    assert (rig.env_dir / "pixi.lock").read_bytes() == data


def test_env_tar_lists_lock_files_then_sorted_dependencies(rig: EnvRig) -> None:
    (rig.workdir / "pixi.toml").write_text(
        '[pypi-dependencies]\nx = { path = "vendor/x" }\n'
        'y = { path = "vendor/y.whl" }\n'
    )
    (rig.workdir / "vendor" / "x" / "src").mkdir(parents=True)
    (rig.workdir / "vendor" / "x" / "src" / "x.py").write_bytes(b"a = 1\n")
    (rig.workdir / "vendor" / "x" / "b.txt").write_bytes(b"b\xff\n")
    (rig.workdir / "vendor" / "y.whl").write_bytes(b"\x00wheel\r\n")
    snap = read_env(rig.workdir)
    assert snap is not None

    archive = slurm_envs._env_tar(snap)

    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        members = tar.getmembers()
        names = [m.name for m in members]
        assert names == [
            "pixi.lock",
            "pixi.toml",
            "vendor/x/b.txt",
            "vendor/x/src/x.py",
            "vendor/y.whl",
        ]
        for member in members:
            extracted = tar.extractfile(member)
            assert extracted is not None
            assert extracted.read() == (rig.workdir / member.name).read_bytes()


async def test_ensure_env_extracts_the_path_dependency_tree(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.workdir / "pixi.toml").write_text(
        '[pypi-dependencies]\nx = { path = "vendor/x" }\n'
    )
    (rig.workdir / "vendor" / "x" / "src").mkdir(parents=True)
    (rig.workdir / "vendor" / "x" / "src" / "x.py").write_text("a = 1\n")
    rig.hash = lock_hash(rig.workdir)
    rig.env_dir = rig.remote_root / "envs" / str(rig.hash)

    await make_envs().ensure_env(str(rig.workdir))

    assert (rig.env_dir / "vendor" / "x" / "src" / "x.py").read_text() == "a = 1\n"
    assert (rig.env_dir / "pixi.toml").is_file()


async def test_ensure_env_an_unmakeable_envs_dir_fails_fast(
    make_envs: Callable[..., RemoteEnvStore], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.remote_root / "envs").write_text("not a directory")

    started = time.monotonic()
    with pytest.raises(TransportError):
        await make_envs().ensure_env(str(rig.workdir))

    assert time.monotonic() - started < 5
    assert rig.sruns == []


async def test_ensure_env_a_bootstrap_transport_failure_propagates_as_transport_error(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = make_transport()
    envs = RemoteEnvStore(transport)
    real = transport._session.run

    async def run(command: str, **kwargs: object) -> object:
        if "WANT_VERSION" in command:
            msg = "ssh timed out after 600s"
            raise TransportError(msg)
        return await real(command, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(transport._session, "run", run)

    with pytest.raises(TransportError, match="ssh timed out"):
        await envs.ensure_env(str(rig.workdir))


def test_install_srun_args_carry_the_profiles_partition_and_account() -> None:
    assert install_srun_args(ProfileResources("p", "a")) == [
        "--ntasks=1",
        "--cpus-per-task=2",
        "--time=60",
        "--job-name=pypsa-app-env",
        "--partition=p",
        "--account=a",
    ]
    assert "--partition=p" not in install_srun_args(ProfileResources(None, None))
