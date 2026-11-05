"""The `add_backend` tool: its local-mode gate, the flag's plumbing and its body."""

import pytest

from pypsa_app.backend.agent import backends_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.agent.backends import AddBackendResult
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.support.agent import bare_deps, deps_for, make_turn, run_context, tool_names
from tests.support.agent_services import stub_service


@pytest.mark.parametrize("local_mode", [True, False])
async def test_add_backend_is_offered_only_in_local_mode(*, local_mode: bool) -> None:
    deps = bare_deps(local_mode=local_mode)

    assert ("add_backend" in await tool_names(deps)) is local_mode


def test_turn_deps_default_to_server_mode() -> None:
    assert bare_deps().local_mode is False


@pytest.mark.parametrize("local_mode", [True, False])
def test_turn_input_flag_reaches_the_deps(*, local_mode: bool) -> None:
    turn = make_turn(local_mode=local_mode)

    deps = turn_deps(
        turn, CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())
    )

    assert deps.local_mode is local_mode


def _deps(db) -> TurnDeps:
    return deps_for(db, local_mode=True)


async def test_add_backend_returns_the_created_body(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = _deps(engine_db)
    register = stub_service(
        monkeypatch,
        backends_tools,
        "register_backend",
        returns=AddBackendResult(
            name="z3",
            entry="- {name: z3, type: slurm-ssh, host: z3}",
            profile_found=True,
            profile_hint=None,
        ),
    )

    result = await backends_tools.add_backend(
        run_context(deps), "z3", remote_root="/scratch/me"
    )

    assert result == {
        "name": "z3",
        "entry": "- {name: z3, type: slurm-ssh, host: z3}",
        "profile_found": True,
        "profile_hint": None,
    }
    assert register.kwargs == {
        "alias": "z3",
        "name": None,
        "remote_root": "/scratch/me",
    }


async def test_add_backend_returns_a_refusal_as_an_error(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        backends_tools,
        "register_backend",
        raises=UnprocessableError("ssh z3 failed: Host key verification failed."),
    )

    result = await backends_tools.add_backend(run_context(_deps(engine_db)), "z3")

    assert result == {"error": "ssh z3 failed: Host key verification failed."}


async def test_add_backend_refuses_in_server_mode(engine_db) -> None:
    result = await backends_tools.add_backend(run_context(_deps(engine_db)), "z3")

    assert "error" in result
