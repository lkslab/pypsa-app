"""The app side of the `slurm-ssh` backend: its construction and error mapping."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.models import BackendType, ComputeBackendRow, Project
from pypsa_app.backend.services.runs import compute
from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import (
    compute_backend_for,
    mirror_rules,
    slurm_transport,
)
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
    slurm_backend,
    slurm_runner_config,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import write_project_identity
from pypsa_app.backend.workdir.record import RECORD_SUFFIX
from runner import control
from runner.backend import ShellBackend
from runner.errors import TransportError
from runner.models import JobCreate
from runner.transports.slurm_envs import RemoteEnvStore
from runner.transports.slurm_ssh import (
    REASON_PROFILE_MISSING,
    SlurmSshTransport,
)
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.runner import build_slurm_transport
from tests.support.slurm_shim import write_slurm_profile, write_slurm_shims

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

JOB_ID = "job-1"


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (path / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
    return directory


def _spec(tmp_path: Path, **overrides: object) -> SlurmSshBackendSpec:
    key_path = tmp_path / "id_ed25519"
    known_hosts = tmp_path / "known_hosts"
    key_path.touch(exist_ok=True)
    known_hosts.touch(exist_ok=True)
    fields: dict[str, object] = {
        "name": "cluster",
        "type": "slurm-ssh",
        "host": "cluster",
        "user": "u",
        "key_path": str(key_path),
        "known_hosts": str(known_hosts),
        "remote_root": str(tmp_path / "remote"),
    }
    fields.update(overrides)
    return SlurmSshBackendSpec.model_validate(fields)


def _fake_pixi(tmp_path: Path) -> None:
    pixi_dir = tmp_path / "remote" / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True, exist_ok=True)
    write_fake_pixi(pixi_dir, sleep=0.1)


# --- construction ------------------------------------------------------------


def test_compute_backend_for_builds_the_adapter_over_the_slurm_transport(
    engine_db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    settings.backends_file_path.write_text("""\
backends:
  - name: cluster
    type: slurm-ssh
    host: cluster.invalid
    remote_root: /scratch/pypsa-app
    profile: fast
    snakemake_args: ["--jobs", "7"]
""")
    row = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH, is_active=True)

    backend = compute_backend_for(row)

    assert isinstance(backend, ComputeAdapter)
    shell = backend._shell
    assert isinstance(shell, ShellBackend)
    assert isinstance(backend._mirror, SlurmSshTransport)
    config = shell._config
    assert config.local_runtime == "slurm"
    assert config.default_snakemake_args[:2] == ["--profile", "fast"]
    assert config.default_snakemake_args[2:] == ["--jobs", "7"]
    assert config.pixi_path == "/scratch/pypsa-app/.pixi/bin/pixi"
    assert config.site_tier == "/scratch/pypsa-app/.cache"


def test_slurm_runner_config_names_the_profile_first(tmp_path: Path) -> None:
    config = slurm_runner_config(_spec(tmp_path, snakemake_args=["--cores", "2"]))

    assert config.default_snakemake_args == ["--profile", "slurm", "--cores", "2"]
    assert config.pixi_path == f"{tmp_path}/remote/.pixi/bin/pixi"


def test_the_control_dir_sits_under_ssh_control_root_not_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    transport = slurm_transport(_spec(tmp_path))

    control_dir = transport._session._control_dir
    assert control_dir == tmp_path / f"pypsa-app-ssh-{os.getuid()}"
    assert not str(control_dir).startswith(str(settings.data_dir_path))


def test_slurm_transport_maps_a_refused_control_root_to_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refused() -> Path:
        msg = "refusing ssh control root /tmp/x: not a directory"
        raise TransportError(msg)

    monkeypatch.setattr(compute, "ssh_control_root", _refused)

    with pytest.raises(UnavailableError, match="refusing ssh control root"):
        slurm_transport(_spec(tmp_path))


def test_the_spec_reaches_the_ssh_target_and_the_transport(tmp_path: Path) -> None:
    spec = _spec(tmp_path, pixi_cache_dir="/scratch/pixi-cache")

    transport = slurm_transport(spec)
    backend = slurm_backend(transport, spec)

    target = transport._session.target
    assert target.user == "u"
    assert target.key_path == str(tmp_path / "id_ed25519")
    assert target.known_hosts == str(tmp_path / "known_hosts")
    assert backend._shell._envs._pixi_cache_dir == "/scratch/pixi-cache"


async def test_the_slurm_backend_installs_with_the_specs_site_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, built = build_slurm_transport(tmp_path, monkeypatch)
    cache = tmp_path / "pixi-cache"
    spec = built.model_copy(update={"pixi_cache_dir": str(cache)})
    backend = slurm_backend(slurm_transport(spec), spec)
    pixi_dir = tmp_path / "remote" / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True)
    write_fake_pixi(pixi_dir)
    workdir = tmp_path / "workdir"
    _init_git_repo(workdir)

    await backend.ensure_env(str(workdir))

    assert isinstance(backend._shell._envs, RemoteEnvStore)
    calls = (tmp_path / "shims" / "calls.log").read_text().splitlines()
    (srun,) = [line for line in calls if line.startswith("srun ")]
    assert f"PIXI_CACHE_DIR={cache}" in srun


def test_the_transport_never_syncs_converted_records(tmp_path: Path) -> None:
    transport = slurm_transport(_spec(tmp_path))

    assert transport._sync_excludes == (f"*{RECORD_SUFFIX}/",)


def test_compute_reexports_the_transports_collect_result_and_profile_error() -> None:
    from runner.transports.slurm_ssh import CollectResult, ProfileError

    assert compute.CollectResult is CollectResult
    assert compute.ProfileError is ProfileError


# --- mirror_rules ------------------------------------------------------------


def _bound_project(db: Session, workdir: Path, model_id: str | None) -> None:
    """A registered project over `workdir`, stamped so the run sync finds it."""
    project = Project(name="p", path=str(workdir), model_id=model_id)
    db.add(project)
    db.commit()
    write_project_identity(project)


def _pypsa_eur_like(workdir: Path, db: Session) -> None:
    """A hub checkout shaped like pypsa-eur: tracked inputs under `data/`,
    retrieved ones gitignored, its project bound to the `pypsa-eur` model."""
    (workdir / ".gitignore").write_text("/data/bundle/\n/data/*.nc\n/cutouts\n")
    (workdir / "data").mkdir()
    (workdir / "data" / "tracked.csv").write_text("tracked")
    git("add", "-A", cwd=workdir)
    git("commit", "-m", "inputs", cwd=workdir)
    _bound_project(db, workdir, "pypsa-eur")


def test_mirror_rules_of_a_catalog_workdir_name_the_roots_and_ignored_paths(
    workdir: Path, db: Session
) -> None:
    _pypsa_eur_like(workdir, db)
    (workdir / "data" / "retrieved.nc").write_text("retrieved")
    (workdir / "data" / "tracked.csv").write_text("edited")

    rules = mirror_rules(str(workdir))

    assert "/data/" in rules.retrieved_roots
    assert "/cutouts/" in rules.retrieved_roots
    assert "/data/retrieved.nc" in rules.ignored_paths
    assert "/data/tracked.csv" not in rules.ignored_paths


@pytest.mark.parametrize(
    ("ignored", "escaped"),
    [("star*.nc", "/data/star\\*.nc"), ("b[1].nc", "/data/b\\[1].nc")],
)
def test_mirror_rules_escape_an_ignored_path_to_its_literal_name(
    workdir: Path, db: Session, ignored: str, escaped: str
) -> None:
    _pypsa_eur_like(workdir, db)
    (workdir / "data" / ignored).write_text("retrieved")

    rules = mirror_rules(str(workdir))

    assert escaped in rules.ignored_paths


def test_mirror_rules_skip_a_path_holding_a_newline_with_a_warning(
    workdir: Path, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    _pypsa_eur_like(workdir, db)
    (workdir / "data" / "bad\nname.nc").write_text("retrieved")
    (workdir / "data" / "good.nc").write_text("retrieved")

    with caplog.at_level("WARNING"):
        rules = mirror_rules(str(workdir))

    assert "/data/good.nc" in rules.ignored_paths
    assert not any("\n" in path for path in rules.ignored_paths)
    assert "newline" in caplog.text


@pytest.mark.parametrize("model_id", [None, "unknown-model"])
def test_mirror_rules_are_empty_for_a_project_without_a_known_model(
    workdir: Path, db: Session, model_id: str | None
) -> None:
    _bound_project(db, workdir, model_id)
    (workdir / "data").mkdir()
    (workdir / "data" / "x.nc").write_text("x")

    rules = mirror_rules(str(workdir))

    assert rules.retrieved_roots == ()
    assert rules.ignored_paths == ()


def test_mirror_rules_are_empty_without_a_project_identity(workdir: Path) -> None:
    (workdir / "data").mkdir()
    (workdir / "data" / "x.nc").write_text("x")

    assert mirror_rules(str(workdir)).retrieved_roots == ()


def test_mirror_rules_raise_503_when_git_cannot_list_ignored_inputs(
    workdir: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pypsa_eur_like(workdir, db)
    monkeypatch.setattr(compute, "ls_files", lambda *_a, **_k: None)

    with pytest.raises(UnavailableError) as exc:
        mirror_rules(str(workdir))

    assert exc.value.detail == "could not list the workdir's ignored inputs"


# --- behavior through the shim ----------------------------------------------


async def test_dispatch_never_re_poisons_the_mirrors_retrieved_inputs(
    tmp_path: Path, shim_dir: Path, workdir: Path, db: Session
) -> None:
    """A truncated retrieved file on the hub must not overwrite the cluster's
    good copy on the next dispatch, and the round trip brings none home."""
    _pypsa_eur_like(workdir, db)
    _fake_pixi(tmp_path)
    transport = slurm_transport(_spec(tmp_path))
    backend = slurm_backend(transport, _spec(tmp_path))
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    good = mirror / "data" / "bundle" / "cutout.nc"
    good.parent.mkdir(parents=True)
    good.write_text("good")
    stale = workdir / "data" / "bundle" / "cutout.nc"
    stale.parent.mkdir(parents=True)
    stale.write_text("truncated")
    (mirror / "data" / "retrieved-on-cluster.nc").write_text("kept")

    await backend.delete(JOB_ID, str(workdir))
    await backend.create("job-2", JobCreate(workdir_path=str(workdir)))
    (mirror / "results").mkdir(exist_ok=True)
    (mirror / "results" / "out.txt").write_text("result")
    stale.unlink()
    await backend.collect("job-2", str(workdir), None)

    assert good.read_text() == "good"
    assert (workdir / "results" / "out.txt").read_text() == "result"
    assert not stale.exists()


async def test_create_on_the_slurm_backend_probes_the_profile_and_pixi_once(
    tmp_path: Path, shim_dir: Path, workdir: Path
) -> None:
    _fake_pixi(tmp_path)
    spec = _spec(tmp_path)
    backend = slurm_backend(slurm_transport(spec), spec)

    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await backend.cancel(JOB_ID, str(workdir))

    calls = (shim_dir / "calls.log").read_text().splitlines()
    ssh = [line for line in calls if line.startswith("ssh ")]
    assert len([line for line in ssh if "snakemake/" in line]) == 1
    assert len([line for line in ssh if line.startswith("ssh PIXI=")]) == 1


async def test_create_without_a_profile_refuses_422_and_pushes_nothing(
    tmp_path: Path,
    shim_dir: Path,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-xdg"))
    if Path("/etc/xdg/snakemake/slurm/config.yaml").exists():  # noqa: ASYNC240 one stat
        pytest.skip("host carries /etc/xdg/snakemake/slurm")
    _fake_pixi(tmp_path)
    spec = _spec(tmp_path)
    transport = slurm_transport(spec)
    backend = slurm_backend(transport, spec)
    (workdir / "pixi.lock").write_text("version: 6\n")

    with pytest.raises(UnprocessableError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    assert exc.value.detail == REASON_PROFILE_MISSING.format(
        name="slurm", host="cluster"
    )
    mirror = Path(await transport.mirror(str(workdir)))
    assert not (mirror / "Snakefile").exists()
    assert not (mirror / control.APP_DIR).exists()


async def test_mirror_verbs_map_an_ssh_failure_to_unavailable(
    tmp_path: Path, shim_dir: Path, workdir: Path
) -> None:
    spec = _spec(tmp_path)
    backend = slurm_backend(slurm_transport(spec), spec)
    (shim_dir / "ssh").write_text(
        "#!/bin/sh\necho 'Connection reset by peer' >&2\nexit 255\n"
    )

    with pytest.raises(UnavailableError, match="Connection reset"):
        await backend.collect(JOB_ID, str(workdir), None)
    with pytest.raises(UnavailableError, match="Connection reset"):
        await backend.read_workdir_tail(str(workdir), "logs/x.log", 100)


async def test_an_unreachable_hosts_health_is_degraded_not_raised(
    tmp_path: Path, shim_dir: Path
) -> None:
    (shim_dir / "ssh").write_text("#!/bin/sh\necho 'no route to host' >&2\nexit 255\n")
    spec = _spec(tmp_path)

    health = await slurm_backend(slurm_transport(spec), spec).health()

    assert health.status == "degraded"
    assert health.transport is False
    assert health.detail


async def test_health_is_ok_over_the_shim(tmp_path: Path, shim_dir: Path) -> None:
    spec = _spec(tmp_path)

    health = await slurm_backend(slurm_transport(spec), spec).health()

    assert health.status == "ok"
    assert health.runtime == "slurm"
