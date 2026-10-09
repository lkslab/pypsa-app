"""Promotion of workdir network files into Network rows.

`promote_network` is handed resolved paths by the workdir store, so these tests
cover both the import itself and the store's guards in front of it.
"""

import shutil
import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.errors import UnsupportedSourceError
from pypsa_app.backend.kernel.workdir import (
    RunInProgressError,
    app_dir,
    project_dir,
    snakemake_cache_dir,
)
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.networks.promote import promote_network
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError
from tests.helpers.workdir import (
    add_live_run,
    link_cached_output,
    pseudo_link,
    put_file,
)


def test_promotion_creates_a_network_under_the_project_tree(promote_env) -> None:
    db, _user, project, source = promote_env

    network = promote_network(db, project, "results/net.nc")

    record = Path(network.record_path)
    assert record.parent == app_dir(project) / "networks"
    assert record.is_dir()
    assert record.name == str(network.id)
    assert network.project_id == project.id
    assert network.source_path == "results/net.nc"
    assert network.filename == "net.nc"
    assert network.name == "net"
    assert source.exists()


def test_promotion_of_an_h5_output_works_like_a_netcdf_one(
    promote_env, sample_network
) -> None:
    db, _user, project, _source = promote_env
    sample_network.export_to_hdf5(project_dir(project) / "results" / "net.h5")

    network = promote_network(db, project, "results/net.h5")

    assert Path(network.record_path).is_dir()
    assert network.components_count["Bus"] == 1


def test_promotion_of_an_xlsx_output_works_like_a_netcdf_one(
    promote_env, sample_network
) -> None:
    db, _user, project, _source = promote_env
    sample_network.export_to_excel(project_dir(project) / "results" / "net.xlsx")

    network = promote_network(db, project, "results/net.xlsx")

    assert Path(network.record_path).is_dir()
    assert network.components_count["Bus"] == 1


def test_promotion_rejects_files_of_other_types(promote_env) -> None:
    db, _user, project, _source = promote_env
    put_file(project, "results/notes.txt")

    with pytest.raises(UnsupportedSourceError, match=r"\.h5, \.nc, \.xlsx"):
        promote_network(db, project, "results/notes.txt")


def test_promoting_the_same_output_twice_makes_two_networks(promote_env) -> None:
    db, _user, project, _source = promote_env

    first = promote_network(db, project, "results/net.nc")
    second = promote_network(db, project, "results/net.nc")

    assert second.id != first.id
    assert Path(first.record_path).is_dir()
    assert Path(second.record_path).is_dir()


def test_promotion_leaves_no_temp_source_behind(promote_env) -> None:
    db, _user, project, _source = promote_env

    promote_network(db, project, "results/net.nc")

    # promote_network keys its scratch dir on the project, not a user, since a
    # promotion has no caller to attribute it to.
    project_dir_ = settings.networks_path / str(project.id)
    leftovers = list(project_dir_.glob("_upload_*")) if project_dir_.is_dir() else []
    assert leftovers == []


def test_promotion_with_a_run_links_source_run_id(promote_env) -> None:
    db, _user, project, _source = promote_env
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="https://example.com/wf",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()

    network = promote_network(db, project, "results/net.nc", run=run)

    assert network.source_run_id == run.id


def test_promotion_through_a_cache_symlink_uses_the_key_as_the_display_name(
    store_env, nc_file: Path
) -> None:
    """The cache target's own filename is a scheduler-internal cache key, so
    the suffix check and the reported filename must come from the request
    key rather than from `resolve_workdir_file`'s now fully-resolved return.
    """
    db, _user, project = store_env
    cache_file = snakemake_cache_dir() / "output-cache" / "opaque-cache-key"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(nc_file, cache_file)
    link_cached_output(project, "results/cached.nc", cache_file)

    network = promote_network(db, project, "results/cached.nc")

    assert network.filename == "cached.nc"
    assert network.source_path == "results/cached.nc"


def test_promotion_through_a_pseudo_symlink_imports_the_targets_bytes(
    store_env, nc_file: Path
) -> None:
    db, _user, project = store_env
    cache_file = snakemake_cache_dir() / "output-cache" / "opaque-cache-key"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(nc_file, cache_file)
    pseudo_link(project, "results/cached.nc", str(cache_file))

    network = promote_network(db, project, "results/cached.nc")

    assert network.filename == "cached.nc"
    assert network.source_path == "results/cached.nc"
    assert Path(network.record_path).is_dir()


def test_promotion_inside_a_registered_directory(registered_env, nc_file: Path) -> None:
    db, _user, project = registered_env
    source = Path(project.path) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)

    network = promote_network(db, project, "results/net.nc")

    assert (
        Path(network.record_path).parent
        == Path(project.path) / ".pypsa-app" / "networks"
    )


def test_promotion_is_refused_while_live(promote_env) -> None:
    db, _user, project, _source = promote_env
    add_live_run(db, project, RunStatus.RUNNING)

    with pytest.raises(RunInProgressError):
        promote_network(db, project, "results/net.nc")


def test_promotion_refuses_a_key_escaping_the_workdir_before_any_temp_file(
    promote_env,
) -> None:
    db, _user, project, _source = promote_env
    # A real file one level above the workdir, so only the escape guard stops it.
    (project_dir(project).parent / "x.nc").write_bytes(b"outside")

    with pytest.raises(InvalidPathError):
        promote_network(db, project, "../x.nc")

    scratch = settings.networks_path / str(project.id)
    assert not scratch.exists() or list(scratch.glob("_upload_*")) == []
