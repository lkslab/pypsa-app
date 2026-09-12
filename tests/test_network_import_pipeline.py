"""The network import pipeline, unit level.

Covers the size-limited streaming write, the extension gate, the conversion of
a source file into a record directory, and metadata extraction off a tiny
in-memory PyPSA network.
"""

import shutil
from pathlib import Path

import pandas as pd
import pypsa
import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import PayloadTooLargeError, UnsupportedSourceError
from pypsa_app.backend.models import Network, Project, User
from pypsa_app.backend.services.network_import import (
    check_source_suffix,
    commit_imported_network,
    import_network_file,
)
from pypsa_app.backend.services.network_info import extract_network_info
from pypsa_app.backend.services.network_load import (
    NetworkCollectionService,
    NetworkService,
)
from pypsa_app.backend.services.uploads import make_temp_path, stream_to_file_with_limit
from pypsa_app.backend.settings import settings

# --- stream_to_file_with_limit -------------------------------------------


def test_stream_writes_all_chunks(tmp_path: Path) -> None:
    dest = tmp_path / "out.bin"

    written = stream_to_file_with_limit([b"ab", b"", b"cde"], dest, max_bytes=100)

    assert written == 5
    assert dest.read_bytes() == b"abcde"


def test_stream_raises_when_the_limit_is_exceeded(tmp_path: Path) -> None:
    dest = tmp_path / "toobig.bin"

    with pytest.raises(PayloadTooLargeError, match="too large"):
        stream_to_file_with_limit([b"x" * 6, b"y" * 6], dest, max_bytes=10)


# --- the extension gate ---------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("net.nc", ".nc"), ("net.h5", ".h5"), ("net.xlsx", ".xlsx"), ("NET.NC", ".nc")],
)
def test_accepted_extensions_are_normalized(filename: str, expected: str) -> None:
    assert check_source_suffix(filename) == expected


@pytest.mark.parametrize("filename", ["net.zip", "net", "net.csv"])
def test_other_extensions_are_refused_naming_the_accepted_ones(filename: str) -> None:
    with pytest.raises(UnsupportedSourceError, match=r"\.h5, \.nc, \.xlsx") as excinfo:
        check_source_suffix(filename)

    assert "Only" in str(excinfo.value)


# --- _generate_unique_names_from_paths -----------------------------------


def test_colliding_stems_are_disambiguated_by_parent() -> None:
    paths = [Path("/a/net"), Path("/b/net")]

    names = NetworkCollectionService._generate_unique_names_from_paths(paths)

    assert names == ["net", "b_net"]


def test_no_network_is_dropped_when_parents_collide_too() -> None:
    """Three identical paths still yield three distinct names."""
    paths = [Path("/x/net"), Path("/x/net"), Path("/x/net")]

    names = NetworkCollectionService._generate_unique_names_from_paths(paths)

    assert names == ["net", "x_net", "x_net_2"]
    assert len(set(names)) == len(paths)


# --- make_temp_path -------------------------------------------------------


def test_make_temp_path_is_user_scoped_and_unique(app_factory) -> None:
    app_factory()

    first = make_temp_path("user-1", ".nc")
    second = make_temp_path("user-1", ".nc")

    assert first.parent.name == "user-1"
    assert first.parent.is_dir()
    assert first != second


def test_make_temp_path_keeps_the_source_suffix(app_factory) -> None:
    """pypsa picks its reader off the name, so the temp copy has to carry it."""
    app_factory()

    assert make_temp_path("user-1", ".xlsx").suffix == ".xlsx"
    assert make_temp_path("user-1", ".H5").suffix == ".h5"


# --- metadata / dimensions extraction ------------------------------------


@pytest.fixture
def tiny_network() -> pypsa.Network:
    """A network with named snapshots and one bus."""
    n = pypsa.Network()
    n.name = "tiny"
    n.set_snapshots(pd.date_range("2020-01-01", periods=4, freq="h"))
    n.add("Bus", "b0", carrier="AC")
    return n


def test_extract_network_info_reports_name_and_components(
    tiny_network: pypsa.Network,
) -> None:
    info = extract_network_info(tiny_network)

    assert info["name"] == "tiny"
    assert info["components_count"]["Bus"] == 1


def test_extract_dimensions_counts_snapshots(tiny_network: pypsa.Network) -> None:
    dims = extract_network_info(tiny_network)["dimensions"]

    assert dims["timesteps"]["count"] == 4
    assert "start" in dims["timesteps"]
    assert dims["timesteps"]["freq"] == "h"
    assert dims["periods"]["count"] == 0


def test_the_service_delegates_to_the_same_extraction(import_env) -> None:
    db, user, project, make_upload = import_env
    network = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )

    service = NetworkService(network.record_path, use_cache=False)

    assert service.extract_database_info()["components_count"]["Bus"] == 1


def test_record_size_is_read_off_the_directory(import_env) -> None:
    db, user, project, make_upload = import_env
    network = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )

    service = NetworkService(network.record_path, use_cache=False)

    assert service.get_record_size() == network.record_size
    assert network.record_size > 0


# --- conversion into a record --------------------------------------------


@pytest.fixture
def import_env(app_factory, nc_file: Path):
    """An app, its admin user, a project, and a factory for importable files."""
    app_factory()
    with new_session() as db:
        user = db.scalars(sa.select(User)).one()
        project = Project(user_id=user.id, name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        def make_upload() -> Path:
            dest = make_temp_path(user.id, ".nc")
            shutil.copy(nc_file, dest)
            return dest

        yield db, user, project, make_upload


def test_import_writes_a_record_directory_under_the_user_dir(import_env) -> None:
    db, user, project, make_upload = import_env

    network = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )

    record = Path(network.record_path)
    assert record.is_dir()
    assert record.parent == settings.networks_path / str(user.id)
    assert record.name == str(network.id)
    assert network.filename == "net.nc"


def test_a_failed_commit_takes_the_record_back_down(
    import_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record only exists for the row, so a commit that fails removes it."""
    db, user, project, make_upload = import_env
    network = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )
    record = Path(network.record_path)

    def boom() -> None:
        msg = "connection lost"
        raise RuntimeError(msg)

    monkeypatch.setattr(db, "commit", boom)
    with pytest.raises(RuntimeError, match="connection lost"):
        commit_imported_network(db, network)

    assert not record.exists()


def test_a_network_on_pypsas_default_snapshot_imports(import_env) -> None:
    """The record writer normalizes the ``"now"`` placeholder instead of choking."""
    db, user, project, _make_upload = import_env
    n = pypsa.Network()
    n.add("Bus", "b0", carrier="AC")
    source = make_temp_path(user.id, ".nc")
    n.export_to_netcdf(source)

    network = import_network_file(
        source, "default.nc", user.id, db, project_id=project.id
    )

    assert Path(network.record_path).is_dir()


def test_import_leaves_the_source_file_to_its_caller(import_env) -> None:
    """The record is a conversion, not a move: the temp source is still there."""
    db, user, project, make_upload = import_env
    source = make_upload()

    import_network_file(source, "net.nc", user.id, db, project_id=project.id)

    assert source.exists()


def test_import_stamps_the_given_project(import_env) -> None:
    db, user, project, make_upload = import_env

    network = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )

    assert network.project_id == project.id


def test_identical_sources_become_two_separate_networks(import_env) -> None:
    db, user, project, make_upload = import_env

    first = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )
    second = import_network_file(
        make_upload(), "net.nc", user.id, db, project_id=project.id
    )

    assert first.id != second.id
    assert first.record_path != second.record_path
    assert Path(first.record_path).is_dir()
    assert Path(second.record_path).is_dir()


def test_an_unreadable_source_leaves_no_row_and_no_record(import_env) -> None:
    db, user, project, _make_upload = import_env
    garbage = make_temp_path(user.id, ".nc")
    garbage.write_bytes(b"definitely not netCDF")

    with pytest.raises(Exception, match=r".*"):
        import_network_file(garbage, "net.nc", user.id, db, project_id=project.id)

    user_dir = settings.networks_path / str(user.id)
    assert [p.name for p in user_dir.iterdir()] == [garbage.name]
    assert not db.scalars(sa.select(Network)).all()


def test_a_failed_row_build_takes_the_record_back_down(
    import_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, user, project, make_upload = import_env

    def _boom(*_args, **_kwargs) -> None:
        msg = "metadata parse failed"
        raise ValueError(msg)

    monkeypatch.setattr(
        "pypsa_app.backend.services.network_import.extract_network_info", _boom
    )

    with pytest.raises(ValueError, match="metadata parse failed"):
        import_network_file(
            make_upload(), "net.nc", user.id, db, project_id=project.id
        )

    user_dir = settings.networks_path / str(user.id)
    assert not [p for p in user_dir.iterdir() if p.is_dir()]
    assert not db.scalars(sa.select(Network)).all()
