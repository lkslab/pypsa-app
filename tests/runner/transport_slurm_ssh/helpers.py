"""Shared helpers of the slurm-ssh transport tests."""

from __future__ import annotations

import platform
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from runner import control
from runner.pixi import PIXI_VERSION, lock_hash
from tests.support.pixi import write_fake_pixi

JOB_ID = "job-1"


def _rsync_is_gnu() -> bool:
    if shutil.which("rsync") is None:
        return False
    result = subprocess.run(
        ["rsync", "--version"], capture_output=True, text=True, check=False
    )
    first_line = result.stdout.splitlines()[0] if result.stdout else ""
    return first_line.startswith("rsync  version")


needs_gnu_rsync = pytest.mark.skipif(
    not _rsync_is_gnu(), reason="needs GNU rsync's filter semantics"
)


def _rctl(mirror: str) -> Path:
    return Path(control.control_dir(mirror, JOB_ID))


_ARCH = (
    "x86_64" if platform.machine() == "x86_64" else "aarch64"
) + "-unknown-linux-musl"


class EnvRig:
    """A transport over the shim with a profile, a fake pixi and its call logs."""

    def __init__(self, tmp_path: Path, remote_root: Path, workdir: Path) -> None:
        self.tmp = tmp_path
        self.remote_root = remote_root
        self.workdir = workdir
        self.argv_log = tmp_path / "pixi-argv.log"
        self.calls = tmp_path / "shims" / "calls.log"
        self.hash = lock_hash(workdir)
        self.env_dir = remote_root / "envs" / str(self.hash)

    def place_pixi(self, **kwargs: object) -> None:
        pixi = write_fake_pixi(
            self.tmp,
            argv_log=self.argv_log,
            **kwargs,  # type: ignore[arg-type]
        )
        dest = self.remote_root / ".pixi" / "bin"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(pixi, dest / "pixi")

    def publish_tarball(self, version: str = PIXI_VERSION) -> str:
        stage = self.tmp / "stage"
        stage.mkdir(exist_ok=True)
        pixi = write_fake_pixi(stage, argv_log=self.argv_log, version=version)
        out = self.tmp / "releases" / f"v{version}"
        out.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out / f"pixi-{_ARCH}.tar.gz", "w:gz") as tar:
            tar.add(pixi, arcname="pixi")
        return f"file://{self.tmp / 'releases'}"

    @property
    def sruns(self) -> list[str]:
        if not self.calls.exists():
            return []
        return [x for x in self.calls.read_text().splitlines() if x.startswith("srun ")]
