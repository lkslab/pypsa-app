"""Shared fixtures: env isolation, and the testbench_app ASGI-over-FakeApp harness."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from testbench.api import create_app
from testbench.batches import BatchStore
from testbench.client import AppClient
from testbench.config import BenchConfig
from testbench.evals import cli
from testbench.evals.fidelity import MODES
from testbench.store import SpanStore
from tests.fake_app import FakeApp
from tests.helpers.pr_remote import PrRemote, make_pr_remote

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo

_ENV_PREFIXES = ("TESTBENCH_", "OTEL_EXPORTER_OTLP_")


@pytest.fixture(autouse=True)
def _clear_testbench_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts clean: no leaked TESTBENCH_/OTEL_EXPORTER_OTLP_* env vars."""
    for key in list(os.environ):
        if key.startswith(_ENV_PREFIXES):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _isolated_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A batch run records into a temp store, never the operator's `~/.testbench`.

    Runs after the env clear above (same module, defined later), so it wins."""
    monkeypatch.setenv("TESTBENCH_DATA_DIR", str(tmp_path_factory.mktemp("data")))


def fidelity_model(hits: tuple[str, ...] = ()) -> FunctionModel:
    """A scripted fidelity judge: `no` everywhere except the modes in `hits`."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = {
            mode: {"verdict": "yes" if mode in hits else "no", "why": "scripted"}
            for mode in MODES
        }
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)]
        )

    return FunctionModel(function)


def answer_model(verdict: str = "pass", reason: str = "scripted") -> FunctionModel:
    """A scripted answer judge returning one verdict and reason."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = {"verdict": verdict, "reason": reason}
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)]
        )

    return FunctionModel(function)


@pytest.fixture(autouse=True)
def _clean_fidelity_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Interviews never reach a real model for the fidelity judge."""
    monkeypatch.setattr(cli, "FIDELITY_MODEL", fidelity_model())


@pytest.fixture
async def testbench_app(
    tmp_path: Path,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, FakeApp]]:
    """A testbench app wired to an in-memory store and a FakeApp, over ASGITransport.

    ASGITransport never runs the lifespan, so `create_app` is handed both
    objects up front - this fixture is that seam.
    """
    config = BenchConfig(results_dir=tmp_path)
    store = SpanStore(Path(":memory:"))
    batches = BatchStore(Path(":memory:"))
    fake = FakeApp()
    async with AppClient(config, transport=fake.transport) as client:
        app = create_app(config, store=store, client=client, batches=batches)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as http_client:
            yield app, http_client, fake
    store.close()
    batches.close()


@pytest.fixture(autouse=True)
def _fast_turn_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn is polled every second against the real app, every 10 ms here."""
    monkeypatch.setattr("testbench.client._TURN_POLL_INTERVAL", 0.01)


@pytest.fixture
def pr_remote(tmp_path: Path) -> PrRemote:
    """Local bare remote with two commits; `refs/pull/7/head` is the second."""
    return make_pr_remote(tmp_path / "remote")
