"""The KINDS table is the one place a job kind is described."""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys
import uuid

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.settings import JOB_KINDS, WORKER_KIND_NAMES, settings
from pypsa_app.worker import child, host
from pypsa_app.worker.jobs import (
    CARRIER,
    CHILD_KINDS,
    INLOOP_KINDS,
    KINDS,
    Runtime,
    child_entry,
    runners,
)
from tests.structure.walker import SRC_ROOT, calls_named, parse
from tests.support.settings import settings_override


def test_kinds_cover_the_job_kinds_and_leases() -> None:
    assert set(KINDS) == set(JOB_KINDS) == set(jobs.LEASE)


def test_the_registry_has_no_cell_run_kind() -> None:
    assert "cell_run" not in KINDS


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_each_kind_has_exactly_one_runner(kind: str) -> None:
    entry = KINDS[kind]
    assert (entry.child is None) != (entry.inloop is None)


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_carrier_is_a_capacity(kind: str) -> None:
    assert KINDS[kind].carrier in WORKER_KIND_NAMES


def test_carrier_matches_the_table() -> None:
    assert CARRIER == {k: v.carrier for k, v in KINDS.items()}


def test_runners_are_the_inloop_kinds() -> None:
    runtime = Runtime(log=MemorySessionLog(), exec=None)
    assert runners(runtime).keys() == INLOOP_KINDS


@pytest.mark.parametrize("kind", sorted(CHILD_KINDS))
def test_child_main_reaches_the_entry(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[uuid.UUID] = []

    def spy(ref_id: uuid.UUID) -> int:
        seen.append(ref_id)
        return 0

    monkeypatch.setattr(child, "child_entry", lambda k: spy if k == kind else None)
    ref_id = uuid.uuid4()
    assert child.main([kind, str(ref_id)]) == 0
    assert seen == [ref_id]


def _imports_build_worker_from_host(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "pypsa_app.worker.host"
        and any(alias.name == "build_worker" for alias in node.names)
        for node in ast.walk(tree)
    )


@pytest.mark.parametrize(
    "module_name", ["pypsa_app.backend.boot", "pypsa_app.worker.__main__"]
)
def test_only_the_host_builds_a_worker(module_name: str) -> None:
    tree = parse(SRC_ROOT / f"{module_name.replace('.', '/')}.py")
    assert calls_named(tree, "Worker") == []
    assert _imports_build_worker_from_host(tree)


def test_build_worker_serves_the_task_capacity_kinds() -> None:
    settings_override(worker_kinds="task")
    worker = host.build_worker(
        Runtime(log=MemorySessionLog(), exec=None), nudge=MemoryJobNudge()
    )
    assert worker.kinds == {
        "clone",
        "settle",
        "reconcile",
        "fill",
        "publish",
        "proposal",
    }
    assert worker.capped == {"task"}


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_each_reference_resolves_to_its_entry(kind: str) -> None:
    ref = KINDS[kind].child or KINDS[kind].inloop
    assert ref is not None
    module = importlib.import_module(f"pypsa_app.worker.jobs.{ref}")
    assert callable(module.entry)
    if KINDS[kind].child:
        assert child_entry(kind) is module.entry


def test_importing_the_child_leaves_the_agent_stack_unloaded() -> None:
    code = (
        "import sys, pypsa_app.worker.child\n"
        "bad = [m for m in ('pydantic_ai', 'pypsa_app.backend.agent.turn_job')"
        " if m in sys.modules]\n"
        "sys.exit(','.join(bad) if bad else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_build_worker_hands_its_factory_its_configuration() -> None:
    settings_override(worker_kinds="task")
    nudge = MemoryJobNudge()
    seen: list[dict[str, object]] = []

    def spy(**kwargs: object) -> object:
        seen.append(kwargs)
        return object()

    host.build_worker(
        Runtime(log=MemorySessionLog(), exec=None), nudge=nudge, factory=spy
    )

    (kwargs,) = seen
    assert kwargs["kinds"] == frozenset({"task"})
    assert kwargs["caps"] == settings.worker_caps
    assert kwargs["tick_interval"] == settings.run_sync_interval
    assert kwargs["reconcile"] == settings.runs_enabled
    assert kwargs["nudge"] is nudge
