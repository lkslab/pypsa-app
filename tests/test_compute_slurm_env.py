"""Tests for the slurm-ssh environment setup fragment and profile parsing.

The fragment runs inside the real wrapper script under local bash, with a fake
`srun` and fake pixi on `PATH` and a `file://` release base.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from pypsa_app.backend.services.runs.compute.slurm_env import (
    MSG_ENV_INSTALL,
    MSG_ENV_READY,
    MSG_ENV_READY_CHECK,
    MSG_PIXI_INSTALL,
    MSG_PIXI_READY,
    REASON_ENV_INSTALL_FAILED,
    REASON_ENV_NOT_READY,
    REASON_NO_LOCKFILE,
    REASON_PIXI_BOOTSTRAP_FAILED,
    ProfileParseError,
    ProfileResources,
    build_env_setup,
    env_install_srun_args,
    env_marker_path,
    parse_profile_resources,
    pixi_binary_path,
)
from pypsa_app.backend.services.runs.compute.slurm_ssh import HEARTBEAT_INTERVAL
from runner.control import EXIT_FILE
from runner.pixi import lock_hash
from runner.wrapper import build_wrapper_script
from tests.helpers.slurm_shim import write_slurm_shims
from tests.runner.fakes import write_fake_pixi

VERSION = "0.81.0"
SRUN_ARGS = ["--ntasks=1", "--cpus-per-task=2", "--partition=standard"]
TARGET = (
    "x86_64" if platform.machine() == "x86_64" else "aarch64"
) + "-unknown-linux-musl"

needs_download_tools = pytest.mark.skipif(
    shutil.which("curl") is None or shutil.which("tar") is None,
    reason="curl and tar are required",
)


class Env:
    """One mirror directory the wrapper runs in, with its fakes."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.mirror = root / "mirror"
        self.mirror.mkdir()
        self.ctl = self.mirror / ".pypsa-app" / "runs" / "job"
        self.ctl.mkdir(parents=True)
        self.shims = write_slurm_shims(root / "shims")
        self.remote_root = str(root / "remote")
        self.pixi_path = pixi_binary_path(self.remote_root)
        self.releases = root / "releases"
        self.argv_log = root / "pixi-argv.log"
        self.default_cache = f"{self.remote_root}/.cache/pixi"
        monkeypatch.setenv("PATH", f"{self.shims}:/usr/bin:/bin:/usr/sbin:/sbin")

    def place_pixi(self, **kwargs: object) -> None:
        pixi = write_fake_pixi(
            self.root,
            argv_log=self.argv_log,
            **kwargs,  # type: ignore[arg-type]
        )
        dest = self.root / "remote" / ".pixi" / "bin"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(pixi, dest / "pixi")

    def publish_tarball(self, version: str = VERSION) -> None:
        stage = self.root / "stage"
        stage.mkdir(exist_ok=True)
        pixi = write_fake_pixi(stage, argv_log=self.argv_log, version=version)
        out = self.releases / f"v{version}"
        out.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out / f"pixi-{TARGET}.tar.gz", "w:gz") as tar:
            tar.add(pixi, arcname="pixi")

    def run(
        self,
        *,
        pixi_cache_dir: str | None = None,
        ready_timeout: int | None = None,
        ready_interval: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        knobs: dict[str, int] = {}
        if ready_timeout is not None:
            knobs["ready_timeout"] = ready_timeout
        if ready_interval is not None:
            knobs["ready_interval"] = ready_interval
        setup = build_env_setup(
            pixi_path=self.pixi_path,
            pixi_version=VERSION,
            release_base=f"file://{self.releases}",
            marker_path=env_marker_path(str(self.mirror)),
            srun_args=SRUN_ARGS,
            pixi_cache_dir=pixi_cache_dir or self.default_cache,
            **knobs,
        )
        script = build_wrapper_script(
            pixi_path=self.pixi_path,
            control_dir=str(self.ctl),
            configfile=None,
            snakemake_args=[],
            job_id="job",
            setup_script=setup,
            heartbeat_interval=HEARTBEAT_INTERVAL,
        )
        return subprocess.run(
            ["/bin/bash", "-c", script],
            cwd=self.mirror,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    @property
    def console(self) -> str:
        path = self.ctl / "stdout.log"
        return path.read_text() if path.exists() else ""

    @property
    def reason(self) -> str:
        return (self.ctl / "reason").read_text().strip()

    @property
    def validating_calls(self) -> list[int]:
        """Argv-log indexes of the barrier's validating calls (`-c pass`)."""
        lines = self.argv_log.read_text().splitlines() if self.argv_log.exists() else []
        return [i for i, line in enumerate(lines) if line == "pass"]

    @property
    def srun_calls(self) -> list[str]:
        log = self.shims / "calls.log"
        if not log.exists():
            return []
        return [x for x in log.read_text().splitlines() if x.startswith("srun ")]

    def write_lock(self) -> None:
        (self.mirror / "pixi.lock").write_text("lock\n")
        (self.mirror / "pixi.toml").write_text("[project]\n")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


def test_existing_pixi_is_not_downloaded(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    assert f"pixi {VERSION} ready at {env.pixi_path}" in env.console
    assert "installing pixi" not in env.console


@needs_download_tools
def test_missing_pixi_is_downloaded(env: Env) -> None:
    env.publish_tarball()
    env.write_lock()
    env.run()
    install = f"installing pixi {VERSION} to {env.pixi_path}"
    ready = f"pixi {VERSION} ready at {env.pixi_path}"
    assert install in env.console
    assert env.console.index(install) < env.console.index(ready)
    binary = env.root / "remote" / ".pixi" / "bin" / "pixi"
    assert binary.stat().st_mode & 0o111
    assert list(binary.parent.iterdir()) == [binary]


@needs_download_tools
def test_wrong_version_is_redownloaded(env: Env) -> None:
    env.place_pixi(version="0.1.0")
    env.publish_tarball()
    env.write_lock()
    env.run()
    assert f"installing pixi {VERSION}" in env.console
    assert f"pixi {VERSION} ready at" in env.console


@needs_download_tools
def test_download_404_fails_with_reason(env: Env) -> None:
    env.place_pixi(version="0.1.0")
    env.write_lock()
    result = env.run()
    assert result.returncode != 0
    assert env.reason == REASON_PIXI_BOOTSTRAP_FAILED.format(version=VERSION)
    assert (env.ctl / EXIT_FILE).read_text().strip() != "0"
    assert not env.argv_log.exists()


def test_missing_lockfile_fails_with_reason(env: Env) -> None:
    env.place_pixi()
    result = env.run()
    assert result.returncode != 0
    assert env.reason == REASON_NO_LOCKFILE


def test_first_run_installs_through_srun_and_writes_marker(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    (call,) = env.srun_calls
    for arg in SRUN_ARGS:
        assert arg in call
    assert f"PIXI_CACHE_DIR={env.default_cache}" in call
    assert Path(env.default_cache).is_dir()
    assert "install --locked" in env.argv_log.read_text().splitlines()
    assert "installing the environment from the lockfile" in env.console
    marker = env.mirror / ".pypsa-app" / "env-lock.sha256"
    assert len(marker.read_text().strip()) == 64


def test_configured_pixi_cache_dir_wins(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    cache = env.root / "cache"

    env.run(pixi_cache_dir=str(cache))

    (call,) = env.srun_calls
    assert f"PIXI_CACHE_DIR={cache}" in call
    assert env.default_cache not in call
    assert cache.is_dir()


def test_second_run_skips_install(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    (env.mirror / ".pixi" / "envs").mkdir(parents=True)
    env.run()
    assert len(env.srun_calls) == 1
    assert "environment matches the lockfile, skipping install" in env.console


def test_manifest_edit_reinstalls(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    (env.mirror / ".pixi" / "envs").mkdir(parents=True)
    env.run()
    (env.mirror / "pixi.toml").write_text("[project]\nname = 'x'\n")
    env.run()
    assert len(env.srun_calls) == 2


def test_lockfile_edit_reinstalls_and_removes_the_stale_envs(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    stale = env.mirror / ".pixi" / "envs"
    stale.mkdir(parents=True)
    (env.mirror / "pixi.lock").write_text("changed\n")
    env.run()
    assert len(env.srun_calls) == 2
    assert not stale.exists()


def test_failed_install_reports_code_and_writes_no_marker(env: Env) -> None:
    env.place_pixi(install_exit_code=3)
    env.write_lock()
    result = env.run()
    assert result.returncode != 0
    assert env.reason == REASON_ENV_INSTALL_FAILED.format(code=3)
    assert not (env.mirror / ".pypsa-app" / "env-lock.sha256").exists()


def test_fresh_install_runs_one_validating_call_then_marks(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    lines = env.argv_log.read_text().splitlines()
    (call,) = env.validating_calls
    assert call > lines.index("install --locked")
    assert MSG_ENV_READY_CHECK in env.console
    assert (env.mirror / ".pypsa-app" / "env-lock.sha256").exists()


def test_warm_start_makes_no_validating_call(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    (env.mirror / ".pixi" / "envs").mkdir(parents=True)
    env.run()
    assert len(env.validating_calls) == 1
    assert env.console.count(MSG_ENV_READY_CHECK) == 1


def test_barrier_retries_until_the_env_is_usable(env: Env) -> None:
    env.place_pixi(ready_after=2)
    env.write_lock()
    result = env.run(ready_timeout=3, ready_interval=1)
    assert result.returncode == 0
    assert len(env.validating_calls) == 3
    assert (env.mirror / ".pypsa-app" / "env-lock.sha256").exists()


def test_exhausted_barrier_fails_with_reason_and_no_marker(env: Env) -> None:
    env.place_pixi(ready_after=99)
    env.write_lock()
    result = env.run(ready_timeout=2, ready_interval=1)
    assert result.returncode != 0
    assert env.reason == REASON_ENV_NOT_READY.format(seconds=2)
    assert not (env.mirror / ".pypsa-app" / "env-lock.sha256").exists()


def test_wrapper_probe_runs_after_the_barrier(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    lines = env.argv_log.read_text().splitlines()
    probes = [x for x in lines if x.startswith("import ")]
    assert probes
    assert lines.index(probes[0]) > env.validating_calls[0]


def test_message_constants_carry_stable_substrings() -> None:
    assert "ready at" in MSG_PIXI_READY
    assert MSG_PIXI_READY.startswith("[pypsa-app] ")
    assert MSG_PIXI_INSTALL.startswith("[pypsa-app] ")
    assert "skipping install" in MSG_ENV_READY
    assert "as a Slurm job" in MSG_ENV_INSTALL
    assert MSG_ENV_READY_CHECK.startswith("[pypsa-app] ")
    assert "login node" in MSG_ENV_READY_CHECK
    assert "not usable from the login node" in REASON_ENV_NOT_READY
    assert "{seconds}" in REASON_ENV_NOT_READY


def test_parse_list_form() -> None:
    text = "default-resources:\n  - slurm_partition=standard\n  - slurm_account=acc\n"
    assert parse_profile_resources(text) == ProfileResources("standard", "acc")


def test_parse_mapping_form() -> None:
    text = "default-resources:\n  slurm_partition: standard\n"
    assert parse_profile_resources(text) == ProfileResources("standard", None)


def test_parse_quoted_values_are_stripped() -> None:
    text = (
        "default-resources:\n"
        "  - slurm_partition='standard'\n"
        '  - slurm_account="acc"\n'
    )
    assert parse_profile_resources(text) == ProfileResources("standard", "acc")


def test_parse_expressions_are_ignored() -> None:
    text = (
        "default-resources:\n"
        "  - slurm_partition=attempt*2000\n"
        "  - slurm_account=lambda w: 'x'\n"
    )
    assert parse_profile_resources(text) == ProfileResources(None, None)


@pytest.mark.parametrize("text", ["a: [", "- just\n- a list\n", ""])
def test_parse_invalid_documents_raise(text: str) -> None:
    with pytest.raises(ProfileParseError):
        parse_profile_resources(text)


def test_srun_args() -> None:
    base = ["--ntasks=1", "--cpus-per-task=2", "--time=60", "--job-name=pypsa-app-env"]
    assert env_install_srun_args(ProfileResources(None, None)) == base
    assert env_install_srun_args(ProfileResources("p", "a")) == [
        *base,
        "--partition=p",
        "--account=a",
    ]


def test_marker_equals_lock_hash_for_the_same_files(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    (env.mirror / "pyproject.toml").write_text("[tool.pixi]\n")
    env.run()
    marker = env.mirror / ".pypsa-app" / "env-lock.sha256"
    assert marker.read_text().strip() == lock_hash(env.mirror)


def test_reinstall_removes_the_old_envs_dir(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    old = env.mirror / ".pixi" / "envs" / "default"
    old.mkdir(parents=True)
    (old / "stale").write_text("x")
    env.run()
    assert len(env.srun_calls) == 1
    assert not (old / "stale").exists()


def test_matching_marker_keeps_envs_and_runs_no_srun(env: Env) -> None:
    env.place_pixi()
    env.write_lock()
    env.run()
    keep = env.mirror / ".pixi" / "envs" / "keep"
    keep.parent.mkdir(parents=True)
    keep.write_text("x")
    env.run()
    assert len(env.srun_calls) == 1
    assert keep.exists()
