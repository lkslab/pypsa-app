"""Fixtures and gating for the real-model prompt-eval suite.

Nothing here is exercised without a real LLM behind it: `EVAL_MODEL_URL`,
`EVAL_MODEL_KEY` and `EVAL_MODEL` name an OpenAI-compatible endpoint, a key
and a model id, wired into the in-process app's runtime settings store (the
same one a local-mode user edits from Settings) so a session's turn resolves
straight to that provider through `services/agent/turn_spec.py::_model_block`.

Everything collected under this directory is marked ``eval`` by the hook at
the bottom, the same pattern `tests/integration/conftest.py` uses for its
directory, and the ini ``addopts`` deselects that marker so a plain
``uv run pytest`` skips the suite. Missing credentials additionally skip
every marked item at collection time (before any fixture runs a migration or
opens a socket), so `-m eval` alone still reports real skips instead of
racing a turn against an unconfigured provider. One test in
`test_figure_prompts.py` is deliberately exempted from the `eval` mark (by
name, below) so it keeps running in the default suite: it is the structural
proof that the other cases stay out.
"""

import asyncio
import os
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
import uvicorn
from sqlalchemy import select

from agent.tools import core_toolset
from pypsa_app.backend import runtime_settings
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.models import (
    AgentModel,
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.services.agent.turn_spec import LOCAL_APP_URL_ENV
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.evals.exec_cases import seed_exec_project

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
KNOWLEDGE_ROOT = Path(__file__).parent.parent / "fixtures" / "knowledge"

ENV_URL = "EVAL_MODEL_URL"
ENV_KEY = "EVAL_MODEL_KEY"
ENV_MODEL = "EVAL_MODEL"
_REQUIRED_ENV = (ENV_URL, ENV_KEY, ENV_MODEL)

# The tests kept out of the auto-mark below, see the module docstring.
_UNMARKED_TESTS = frozenset({"test_eval_suite_is_skipped_without_credentials"})


def missing_env_vars() -> list[str]:
    """The names of the required eval env vars that are unset or blank."""
    return [name for name in _REQUIRED_ENV if not os.environ.get(name)]


@pytest.fixture(scope="session")
def eval_model_env() -> tuple[str, str, str]:
    """The three configured env vars.

    Only reached by a test that survived the collection-time skip below, so
    all three are guaranteed present.
    """
    return os.environ[ENV_URL], os.environ[ENV_KEY], os.environ[ENV_MODEL]


@pytest.fixture
def app(app_factory) -> "FastAPI":
    """The agent router plus the projects router, in local mode.

    The bundled knowledge tree is package data a bare checkout may not carry;
    every other in-process agent test points at this fixture tree instead.
    `agent_service_secret` signs the turn token the agent's own tool calls
    (`write_file`, `create_chart`, ...) carry back to this same app over the
    back-channel; local mode never needs the agent-service URL, but the
    token signing key is unconditional, the same as every other in-process
    agent test that actually runs a turn. The projects router is mounted
    too, with the charts router, so a case can fetch a created chart back to
    check what it rendered. `agent_exec_python` is this interpreter so exec
    (`run_python`) has pypsa.
    """
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (projects_router, f"{API_V1_PREFIX}/projects"),
        (charts_router, API_V1_PREFIX),
        knowledge_root=KNOWLEDGE_ROOT,
        agent_service_secret="eval-turn-secret",
        agent_exec_python=sys.executable,
    )


class _ReadySignalServer(uvicorn.Server):
    """`uvicorn.Server`, with a cross-thread signal for "sockets are bound".

    `server.started` flips true at the same moment, but polling it from the
    fixture's own event loop would be a busy-wait across threads; this sets a
    plain `threading.Event`, the primitive actually meant for that, the
    instant `startup` (still running on the server's own thread and loop)
    finishes.
    """

    def __init__(self, config: uvicorn.Config, ready: threading.Event) -> None:
        super().__init__(config)
        self._ready = ready

    async def startup(self, sockets: list | None = None) -> None:
        await super().startup(sockets=sockets)
        self._ready.set()


@pytest.fixture
async def live_base_url(
    app: "FastAPI", monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[str]:
    """Serve `app` on a real loopback socket, its URL as the base for the client.

    The model's own tool calls (`write_file`, `attach_figure`, ...) are real
    `httpx` requests the turn makes back to `app_base_url` -- `agent/loop.py`
    opens its own `httpx.AsyncClient` with the default network transport, not
    an ASGI one, the same as production. An in-process ASGI transport has
    nothing for that second hop to dial into, so the eval needs an actual
    bound port here, unlike every other in-process agent test (which drives
    `_impl` functions directly against a hand-built `TurnDeps.http` instead of
    letting a turn build its own). Runs in a background thread with its own
    event loop -- `uvicorn.Server.serve` is a blocking `asyncio.run`, and this
    fixture's own loop is busy running the test.

    Local mode resolves the turn's own `app_base_url` from
    `PYPSA_APP_LOCAL_APP_URL` (`services/agent/turn_spec.py::resolve_app_url`),
    not from this fixture's return value, so it is repinned here to the
    actual bound port -- the global test default (conftest's `_local_app_url`)
    names a fixed, unbound port 8000 that nothing here listens on.
    """
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    ready = threading.Event()
    server = _ReadySignalServer(config, ready)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        if not await asyncio.to_thread(ready.wait, 10):
            msg = (
                "the eval's live server did not start within 10s "
                f"(server thread alive={thread.is_alive()})"
            )
            raise RuntimeError(msg)
        port = server.servers[0].sockets[0].getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        monkeypatch.setenv(LOCAL_APP_URL_ENV, base_url)
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        if thread.is_alive():
            msg = "the eval's live server thread did not stop within 10s of shutdown"
            raise RuntimeError(msg)


@pytest.fixture
async def http(live_base_url: str) -> AsyncIterator[httpx.AsyncClient]:
    """A real network client against the live server, see `live_base_url`."""
    async with httpx.AsyncClient(base_url=live_base_url, timeout=60.0) as client:
        yield client


def withhold_tools(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Hide core tools from the model by swapping their `prepare` for one
    returning None, in this process only.

    An unknown name raises `KeyError`, so a rename fails loudly instead of
    leaving the tool visible and the eval measuring nothing.
    """

    async def hidden(ctx: object, tool_def: object) -> None:
        return None

    for name in names:
        monkeypatch.setattr(core_toolset.tools[name], "prepare", hidden)


@pytest.fixture
def project(
    db: "Session", tmp_path: Path, eval_model_env: tuple[str, str, str]
) -> Project:
    """A registered temp project with one solved network and a workflow config
    tree, its owner's assistant wired to the eval model.

    Registered (``path`` set) rather than provisioned, so no workflow clone is
    needed before the agent's file tools can read and write in it.
    """
    base_url, api_key, model = eval_model_env
    runtime_settings.set_value(db, runtime_settings.KEY_BASE_URL, base_url)
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, api_key)
    db.add(AgentModel(id=model, is_default=True))
    db.commit()

    owner = db.scalar(select(User).where(User.username == "system"))
    assert owner is not None, "app_factory always seeds the 'system' admin"
    workdir = tmp_path / "project"
    workdir.mkdir()
    project_row = Project(name="eval-prompts", path=str(workdir))
    project_row.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project_row)
    db.commit()
    db.refresh(project_row)
    seed_exec_project(workdir)
    return project_row


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test under this directory `eval`, skipping them at collection
    time when the three env vars are not all set.

    Conftest hooks run before the builtin marker plugin deselects on `-m`, so
    the ini `addopts` sees these marks and drops the suite from a plain
    `uv run pytest`, mirroring `tests/integration/conftest.py`. The skip mark
    added here is a second, independent mechanism: it fires even when `-m
    eval` re-selects the directory explicitly, so an operator who forgets the
    three env vars gets a real "skipped" instead of a hang against an
    unconfigured provider or a confusing error deep in `open_interactive_turn`.
    """
    here = Path(__file__).parent
    missing = missing_env_vars()
    reason = (
        "needs EVAL_MODEL_URL, EVAL_MODEL_KEY and EVAL_MODEL; missing: "
        + ", ".join(missing)
    )
    saw_any = False
    saw_unmarked: set[str] = set()
    for item in items:
        path = getattr(item, "path", None)
        if path is None or not Path(path).is_relative_to(here):
            continue
        saw_any = True
        if item.name in _UNMARKED_TESTS:
            saw_unmarked.add(item.name)
            continue
        item.add_marker(pytest.mark.eval)
        if missing:
            item.add_marker(pytest.mark.skip(reason=reason))
    # A rename of the gate test would silently fold it into the `eval` mark
    # and drop it from the default suite -- the one test whose entire job is
    # proving the other cases stay out. Fail collection loudly instead of
    # losing that guarantee quietly.
    if saw_any and saw_unmarked != _UNMARKED_TESTS:
        msg = (
            f"{sorted(_UNMARKED_TESTS - saw_unmarked)} not collected under {here}; "
            "update _UNMARKED_TESTS here if the gate test was renamed"
        )
        raise RuntimeError(msg)
