"""The Prefect flows the background jobs run as.

Each flow is called directly under an ephemeral Prefect API with the service it
wraps monkeypatched, so what is pinned here is the result envelope — status,
task id, echoed request, sanitized error — and not the physics underneath.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import prefect
import pytest
import respx

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.tasks import flows

pytestmark = pytest.mark.prefect


@contextmanager
def _mocked_http() -> Iterator[respx.MockRouter]:
    """respx, with the flow run's own calls to the Prefect API left alone."""
    with respx.mock as mock:
        mock.route(host__in=("127.0.0.1", "localhost")).pass_through()
        yield mock


class _FakeNetwork:
    def __init__(self) -> None:
        self.id = uuid.uuid4()
        self.filename = "grid.nc"
        self.record_path = f"/records/{self.id}"
        self.record_size = 42


class _FakeSession:
    """Records the session lifecycle `_import_from_file` is supposed to drive."""

    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def refresh(self, obj: Any) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def test_a_successful_flow_wraps_the_service_result_in_a_success_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(flows, "get_statistics_service", lambda **_kw: {"rows": [1, 2]})

    result = flows.get_statistics_flow(
        record_paths=["a"], statistic="capacity", parameters={"groupby": "carrier"}
    )

    assert result["status"] == "success"
    assert result["data"] == {"rows": [1, 2]}
    assert result["request"] == {
        "record_paths": ["a"],
        "statistic": "capacity",
        "parameters": {"groupby": "carrier"},
    }
    assert result["error"] is None
    assert result["generated_at"] is not None


def test_the_task_id_is_the_flow_run_id(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def record(**_kwargs: Any) -> dict[str, Any]:
        context = prefect.context.get_run_context()
        seen["flow_run_id"] = str(context.flow_run.id)
        return {}

    monkeypatch.setattr(flows, "get_statistics_service", record)

    result = flows.get_statistics_flow(
        record_paths=["a"], statistic="capacity", parameters={}
    )

    assert result["task_id"] == seen["flow_run_id"]
    assert uuid.UUID(result["task_id"])


def test_a_raising_service_becomes_an_error_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**_kwargs: Any) -> dict[str, Any]:
        msg = "Unknown statistic: nonsense"
        raise ValueError(msg)

    monkeypatch.setattr(flows, "get_plot_service", boom)

    result = flows.get_plot_flow(
        record_paths=["a"], statistic="nonsense", plot_type="bar", parameters={}
    )

    assert result["status"] == "error"
    assert result["error"] == "Unknown statistic: nonsense"
    assert result["data"] is None
    assert result["request"] is None
    assert uuid.UUID(result["task_id"])


def test_an_internal_failure_is_sanitized_before_it_reaches_the_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**_kwargs: Any) -> dict[str, Any]:
        msg = "/srv/secret/path.nc"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(flows, "get_statistics_service", boom)

    result = flows.get_statistics_flow(
        record_paths=["/srv/secret/path"], statistic="capacity", parameters={}
    )

    assert result["status"] == "error"
    assert result["error"] == "A file system error occurred"
    assert "secret" not in result["error"]


def test_the_batch_flow_passes_its_specs_through_uncached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_batch(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"cap": {"rows": []}}

    monkeypatch.setattr(flows, "get_statistics_batch_service", fake_batch)

    specs = [{"key": "cap", "statistic": "capacity", "parameters": {}}]
    result = flows.get_statistics_batch_flow(record_paths=["a"], specs=specs)

    assert seen == {"record_paths": ["a"], "specs": specs}
    assert result["status"] == "success"
    assert result["data"] == {"cap": {"rows": []}}


def test_the_workspace_flow_hands_the_service_a_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_clone(**kwargs: Any) -> str:
        seen.update(kwargs)
        return "abc1234"

    monkeypatch.setattr(flows, "clone_workspace", fake_clone)
    project_id = uuid.uuid4()

    result = flows.create_workspace_flow(
        project_id=str(project_id), workflow_url="https://example.com/wf.git", ref=None
    )

    assert seen == {
        "project_id": project_id,
        "workflow_url": "https://example.com/wf.git",
        "ref": None,
    }
    assert result["status"] == "success"
    assert result["data"] == "abc1234"


def test_the_workspace_flow_records_the_failure_and_still_returns_an_error_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**_kwargs: Any) -> str:
        msg = "repository not found"
        raise GitError(msg)

    recorded: list[tuple[uuid.UUID, str]] = []

    def fake_record_failure(project_id: uuid.UUID, error: str) -> None:
        recorded.append((project_id, error))

    monkeypatch.setattr(flows, "clone_workspace", boom)
    monkeypatch.setattr(flows, "record_workspace_failure", fake_record_failure)
    project_id = uuid.uuid4()

    result = flows.create_workspace_flow(
        project_id=str(project_id), workflow_url="https://example.com/wf.git", ref=None
    )

    assert result["status"] == "error"
    assert result["error"] == "repository not found"
    assert recorded == [(project_id, "repository not found")]


def test_the_workspace_flow_sanitizes_an_os_error_before_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unlike a `GitError`, an `OSError`'s path-bearing text never reaches
    the recorded, client-facing failure."""

    def boom(**_kwargs: Any) -> str:
        raise OSError("/etc/shadow")

    recorded: list[tuple[uuid.UUID, str]] = []

    def fake_record_failure(project_id: uuid.UUID, error: str) -> None:
        recorded.append((project_id, error))

    monkeypatch.setattr(flows, "clone_workspace", boom)
    monkeypatch.setattr(flows, "record_workspace_failure", fake_record_failure)
    project_id = uuid.uuid4()

    result = flows.create_workspace_flow(
        project_id=str(project_id), workflow_url="https://example.com/wf.git", ref=None
    )

    assert result["status"] == "error"
    assert result["error"] == "A file system error occurred"
    assert recorded == [(project_id, "A file system error occurred")]


def test_the_file_import_flow_commits_and_removes_the_temp_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeSession()
    network = _FakeNetwork()
    monkeypatch.setattr(flows, "new_session", lambda: session)
    monkeypatch.setattr(flows, "import_network_file", lambda *_args, **_kwargs: network)
    tmp = tmp_path / "upload.tmp"
    tmp.write_bytes(b"netcdf")
    user_id = uuid.uuid4()

    result = flows.import_network_from_file_flow(
        tmp_path=str(tmp),
        original_filename="grid.nc",
        user_id=str(user_id),
        project_id=str(uuid.uuid4()),
    )

    assert result["status"] == "success"
    assert result["data"] == {
        "network_id": str(network.id),
        "filename": "grid.nc",
        "size": 42,
    }
    assert session.committed
    assert session.closed
    assert not tmp.exists()


def test_a_failed_file_import_rolls_back_and_still_removes_the_temp_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _FakeSession()

    def boom(*_args: Any, **_kwargs: Any) -> _FakeNetwork:
        msg = "Not a valid PyPSA network"
        raise ValueError(msg)

    monkeypatch.setattr(flows, "new_session", lambda: session)
    monkeypatch.setattr(flows, "import_network_file", boom)
    tmp = tmp_path / "upload.tmp"
    tmp.write_bytes(b"junk")

    result = flows.import_network_from_file_flow(
        tmp_path=str(tmp),
        original_filename="grid.nc",
        user_id=str(uuid.uuid4()),
        project_id=str(uuid.uuid4()),
    )

    assert result["status"] == "error"
    assert result["error"] == "Not a valid PyPSA network"
    assert session.rolled_back
    assert session.closed
    assert not tmp.exists()


def test_the_url_import_flow_rejects_a_url_of_an_unsupported_type() -> None:
    result = flows.import_network_from_url_flow(
        url="https://example.com/grid.zip",
        user_id=str(uuid.uuid4()),
        project_id=str(uuid.uuid4()),
    )

    assert result["status"] == "error"
    assert result["error"] == "Only .h5, .nc, .xlsx files are accepted"


def test_the_url_import_flow_downloads_and_imports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(flows, "validate_external_url", lambda _url: None)
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    seen: dict[str, Any] = {}

    def fake_import(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        seen["content"] = Path(kwargs["tmp_path"]).read_bytes()
        return {"network_id": "n1", "filename": "grid.nc", "size": 6}

    monkeypatch.setattr(flows, "_import_from_file", fake_import)
    user_id = str(uuid.uuid4())

    with _mocked_http() as mock:
        mock.get("https://example.com/grid.nc").mock(
            return_value=httpx.Response(200, content=b"netcdf")
        )
        result = flows.import_network_from_url_flow(
            url="https://example.com/grid.nc",
            user_id=user_id,
            project_id=str(uuid.uuid4()),
        )

    assert result["status"] == "success"
    assert result["data"] == {"network_id": "n1", "filename": "grid.nc", "size": 6}
    assert seen["content"] == b"netcdf"
    assert seen["original_filename"] == "grid.nc"
    assert seen["user_id"] == user_id


def test_a_remote_file_over_the_size_cap_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(flows, "validate_external_url", lambda _url: None)
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings_module.settings, "max_upload_size_mb", 1)
    oversized = 2 * 1024 * 1024

    with _mocked_http() as mock:
        mock.get("https://example.com/big.nc").mock(
            return_value=httpx.Response(
                200, headers={"content-length": str(oversized)}, content=b"x"
            )
        )
        result = flows.import_network_from_url_flow(
            url="https://example.com/big.nc",
            user_id=str(uuid.uuid4()),
            project_id=str(uuid.uuid4()),
        )

    assert result["status"] == "error"
    assert result["error"] == "Remote file too large. Maximum: 1 MB"


def test_every_flow_is_a_prefect_flow_that_persists_its_result() -> None:
    """Status polls read the persisted result, so no flow may opt out."""
    all_flows = [
        flows.get_statistics_flow,
        flows.get_statistics_batch_flow,
        flows.get_plot_flow,
        flows.create_workspace_flow,
        flows.import_network_from_file_flow,
        flows.import_network_from_url_flow,
    ]

    for flow in all_flows:
        assert isinstance(flow, prefect.Flow)
        assert flow.persist_result is True
