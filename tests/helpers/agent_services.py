"""Stand-ins for the services a tool calls, for tests of the tool's own glue.

A tool reaches a service through `agent.calls` on a real session and `Access`, so
a test seeds the rows (`tests.helpers.agent.deps_for`) and swaps only the
service function the tool names.
"""

from __future__ import annotations

import inspect
import uuid
from typing import TYPE_CHECKING, Any

import pytest

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.agent import calls
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import AgentLiveRunResponse
from pypsa_app.backend.workdir.paths import project_dir
from runner.calls.call import Call, ExecResult
from runner.errors import VmBusyError
from tests.helpers.agent import EXEC_CONFIG, FakeEnvs, deps_for, local_exec
from tests.helpers.users import add_project, add_user
from tests.helpers.workdir import materialize

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.agent.deps import TurnDeps

LIVE_ID = "22222222-2222-2222-2222-222222222222"
STARTED = "2026-01-01T00:00:00"


class Stub:
    """The calls a stubbed service received, as `(args, kwargs)` pairs."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    @property
    def called(self) -> bool:
        return bool(self.calls)

    @property
    def kwargs(self) -> dict[str, Any]:
        """The keyword arguments of the last call."""
        return self.calls[-1][1]

    @property
    def args(self) -> tuple[Any, ...]:
        """The positional arguments of the last call."""
        return self.calls[-1][0]


def stub_service(
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    name: str,
    *,
    returns: Any = None,
    raises: BaseException | None = None,
) -> Stub:
    """Replace ``module.name`` with a function that records its call and returns
    ``returns`` (or raises ``raises``), async when the original is."""
    stub = Stub()
    original = getattr(module, name)

    def record(*args: Any, **kwargs: Any) -> Any:
        stub.calls.append((args, kwargs))
        if raises is not None:
            raise raises
        return returns

    if inspect.iscoroutinefunction(original):

        async def fake(*args: Any, **kwargs: Any) -> Any:
            return record(*args, **kwargs)

    else:
        fake = record

    monkeypatch.setattr(module, name, fake)
    return stub


def stub_workflow(monkeypatch: pytest.MonkeyPatch, **fields: object):
    return stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        returns=WorkflowStatusResponse(**fields),
    )


def stub_live_run(monkeypatch: pytest.MonkeyPatch, *, cancellable: bool | None):
    """The live run the write guard sees: none when ``cancellable`` is None."""
    response = (
        AgentLiveRunResponse(run_id=None, status=None, name=None, cancellable=False)
        if cancellable is None
        else AgentLiveRunResponse(
            run_id=uuid.UUID(LIVE_ID),
            status="RUNNING",
            name="base",
            cancellable=cancellable,
        )
    )
    return stub_service(monkeypatch, turn_actions, "session_live_run", returns=response)


class RecordingExecutor:
    """Records every run call and returns a canned success result."""

    pixi = "pixi"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def stream(self, call: Call):
        self.calls.append(
            {
                "argv": call.argv,
                "cwd": call.cwd,
                "timeout": call.timeout,
                "output_cap": call.output_cap,
                "job": call.job,
                "stdin": call.stdin,
                "workdir_readonly": call.policy.workdir_readonly,
            }
        )
        yield "dry run"
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


class BusyExecutor:
    """Always raises VmBusyError, simulating admission exhaustion."""

    pixi = "pixi"

    async def stream(self, call: Call):
        raise VmBusyError("no VM slot available, try again shortly")
        yield


@pytest.fixture
def project_row(engine_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    row = add_project(engine_db, add_user(engine_db))
    row.workflow_sha = "a" * 40
    engine_db.commit()
    materialize(row)
    return row


@pytest.fixture
def project(project_row: Project) -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=str(project_row.id), workdir=str(project_dir(project_row))
    )


@pytest.fixture
def deps(engine_db, project: ProjectDirInfo, project_row: Project) -> TurnDeps:
    user = engine_db.get(User, project_row.members[0].user_id)
    return deps_for(
        engine_db,
        user=user,
        project_row=project_row,
        exec=local_exec(EXEC_CONFIG.model_copy(), envs=FakeEnvs()),
        project=project,
    )
