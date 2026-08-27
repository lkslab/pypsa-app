"""The network import pipeline, unit level.

Covers the size-limited streaming write, the name collision fix that must never
drop a network, and metadata extraction off a tiny in-memory PyPSA network.
"""

import shutil
from pathlib import Path

import pandas as pd
import pypsa
import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, User, Visibility
from pypsa_app.backend.services.network import (
    NetworkCollectionService,
    NetworkService,
    import_network_file,
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.settings import settings

# --- stream_to_file_with_limit -------------------------------------------


def test_stream_writes_all_chunks(tmp_path: Path) -> None:
    dest = tmp_path / "out.bin"

    written = stream_to_file_with_limit([b"ab", b"", b"cde"], dest, max_bytes=100)

    assert written == 5
    assert dest.read_bytes() == b"abcde"


def test_stream_raises_when_the_limit_is_exceeded(tmp_path: Path) -> None:
    dest = tmp_path / "toobig.bin"

    with pytest.raises(ValueError, match="too large"):
        stream_to_file_with_limit([b"x" * 6, b"y" * 6], dest, max_bytes=10)


# --- _generate_unique_names_from_paths -----------------------------------


def test_colliding_stems_are_disambiguated_by_parent() -> None:
    paths = [Path("/a/net.nc"), Path("/b/net.nc")]

    names = NetworkCollectionService._generate_unique_names_from_paths(paths)

    assert names == ["net", "b_net"]


def test_no_network_is_dropped_when_parents_collide_too() -> None:
    """Three identical paths still yield three distinct names."""
    paths = [Path("/x/net.nc"), Path("/x/net.nc"), Path("/x/net.nc")]

    names = NetworkCollectionService._generate_unique_names_from_paths(paths)

    assert names == ["net", "x_net", "x_net_2"]
    assert len(set(names)) == len(paths)


# --- make_temp_path -------------------------------------------------------


def test_make_temp_path_is_user_scoped_and_unique(app_factory) -> None:
    app_factory()

    first = make_temp_path("user-1")
    second = make_temp_path("user-1")

    assert first.parent.name == "user-1"
    assert first.parent.is_dir()
    assert first != second


# --- metadata / dimensions extraction ------------------------------------


@pytest.fixture
def tiny_network_file(app_factory) -> Path:
    """A network with named snapshots and one bus, inside the allowed dir.

    NetworkService runs the path through validate_path, which only admits files
    under settings.data_dir_path, so app_factory points data_dir at tmp_path.
    """
    app_factory()
    n = pypsa.Network()
    n.name = "tiny"
    n.set_snapshots(pd.date_range("2020-01-01", periods=4, freq="h"))
    n.add("Bus", "b0", carrier="AC")
    out = settings.networks_path / "tiny.nc"
    out.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(out)
    return out


def test_extract_database_info_reports_name_and_components(
    tiny_network_file: Path,
) -> None:
    service = NetworkService(tiny_network_file, use_cache=False)

    info = service.extract_database_info()

    assert info["name"] == "tiny"
    assert info["components_count"]["Bus"] == 1


def test_extract_dimensions_counts_snapshots(tiny_network_file: Path) -> None:
    service = NetworkService(tiny_network_file, use_cache=False)

    dims = service.extract_database_info()["dimensions"]

    assert dims["timesteps"]["count"] == 4
    assert "start" in dims["timesteps"]
    assert dims["timesteps"]["freq"] == "h"
    assert dims["periods"]["count"] == 0


def test_file_size_reads_from_disk(tiny_network_file: Path) -> None:
    service = NetworkService(tiny_network_file, use_cache=False)

    assert service.get_file_size() == tiny_network_file.stat().st_size


# --- project propagation --------------------------------------------------


@pytest.fixture
def import_env(app_factory, nc_file: Path):
    """An app, its admin user, a project, and a factory for importable files."""
    app_factory()
    with new_session() as db:
        user = db.scalars(sa.select(User)).one()
        project = Project(user_id=user.id, name="p", visibility=Visibility.PRIVATE)
        db.add(project)
        db.commit()
        db.refresh(project)

        def make_upload() -> Path:
            dest = make_temp_path(user.id)
            shutil.copy(nc_file, dest)
            return dest

        yield db, user, project, make_upload


def test_import_stamps_the_given_project(import_env) -> None:
    db, user, project, make_upload = import_env

    result = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )

    assert result.network.project_id == project.id


def test_import_without_a_project_leaves_the_network_unassigned(import_env) -> None:
    db, user, _project, make_upload = import_env

    result = import_network_file(make_upload(), "net.nc", user.id, db)

    assert result.network.project_id is None


def test_fresh_owned_import_reports_the_moved_dest(import_env) -> None:
    db, user, _project, make_upload = import_env

    result = import_network_file(make_upload(), "net.nc", user.id, db)

    assert result.created_path == Path(result.network.file_path)
    assert result.created_path.is_relative_to(settings.networks_path / str(user.id))
    assert result.created_path.exists()


def test_dedup_hit_reports_no_created_path_and_keeps_the_first_file(
    import_env,
) -> None:
    db, user, _project, make_upload = import_env

    first = import_network_file(make_upload(), "net.nc", user.id, db)
    second = import_network_file(make_upload(), "net.nc", user.id, db)

    assert second.created_path is None
    assert second.network.id == first.network.id
    assert first.created_path.exists()


def test_referenced_import_leaves_the_file_in_place(import_env, nc_file: Path) -> None:
    db, user, _project, _make_upload = import_env
    # A file already under the data dir, referenced in place rather than moved.
    in_place = settings.networks_path / str(user.id) / "referenced.nc"
    in_place.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(nc_file, in_place)

    result = import_network_file(in_place, "net.nc", user.id, db, owned=False)

    assert result.created_path is None
    assert in_place.exists()


def test_post_move_failure_unlinks_the_moved_dest(
    import_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, user, _project, make_upload = import_env

    def _boom(*_args, **_kwargs) -> None:
        msg = "metadata parse failed"
        raise ValueError(msg)

    monkeypatch.setattr(
        "pypsa_app.backend.services.network._apply_network_metadata", _boom
    )

    with pytest.raises(ValueError, match="metadata parse failed"):
        import_network_file(make_upload(), "net.nc", user.id, db)

    user_dir = settings.networks_path / str(user.id)
    assert not list(user_dir.glob("*.nc"))
