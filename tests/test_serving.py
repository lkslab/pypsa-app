"""What the serve loop publishes.

The runtime side of serving (the ephemeral API, the daemon thread) is covered
end-to-end elsewhere; what is pinned here is the deployment table itself, since
a flow missing from it is a job that never runs and a name drift is a
`run_deployment` lookup that 404s.
"""

import pytest

from pypsa_app.backend.tasks import serving

pytestmark = pytest.mark.prefect

# Captured at import time, before the `prefect`-marker autouse fixture in
# conftest.py neuters LocalPrefect.start for the rest of this suite, so the
# idempotency test below can restore the real implementation for itself.
_REAL_LOCAL_PREFECT_START = serving.LocalPrefect.start

# Prefect derives a deployment's flow name from the function name.
EXPECTED_FLOW_NAMES = {
    "get-statistics-flow",
    "get-statistics-batch-flow",
    "get-plot-flow",
    "create-workspace-flow",
    "register-cloned-workflow-flow",
    "import-network-from-file-flow",
    "import-network-from-url-flow",
}


def test_all_deployments_covers_every_flow() -> None:
    deployments = serving.all_deployments()

    assert len(deployments) == len(EXPECTED_FLOW_NAMES)
    assert {d.flow_name for d in deployments} == EXPECTED_FLOW_NAMES


def test_all_deployments_share_one_deployment_name() -> None:
    assert serving.DEPLOYMENT_NAME == "pypsa-app"
    assert {d.name for d in serving.all_deployments()} == {serving.DEPLOYMENT_NAME}


def test_run_deployments_are_served_under_their_own_name() -> None:
    deployments = serving.run_deployments()

    assert serving.RUN_DEPLOYMENT_NAME == "pypsa-app-runs"
    assert [d.flow_name for d in deployments] == [
        "run-workflow-local",
        "run-workflow-snakedispatch",
    ]
    assert {d.name for d in deployments} == {serving.RUN_DEPLOYMENT_NAME}


def test_run_deployments_are_disjoint_from_the_task_deployments() -> None:
    task_flows = {d.flow_name for d in serving.all_deployments()}

    assert not task_flows & {d.flow_name for d in serving.run_deployments()}


def test_run_concurrency_defaults_to_one(monkeypatch) -> None:
    monkeypatch.delenv("PYPSA_RUN_CONCURRENCY", raising=False)

    assert serving.run_concurrency_limit() == 1


def test_run_concurrency_reads_its_env_var(monkeypatch) -> None:
    monkeypatch.setenv("PYPSA_RUN_CONCURRENCY", "4")

    assert serving.run_concurrency_limit() == 4


def test_run_concurrency_ignores_a_non_integer(monkeypatch) -> None:
    monkeypatch.setenv("PYPSA_RUN_CONCURRENCY", "many")

    assert serving.run_concurrency_limit() == 1


async def test_deployments_are_built_even_on_the_event_loop_thread() -> None:
    """`to_deployment` is async-dispatched: in async context it hands back a
    coroutine, and prefect's `serve()` chokes on those. The local lifespan runs
    on the loop thread, so the builders must force the sync path."""
    from prefect.deployments.runner import RunnerDeployment

    built = [*serving.all_deployments(), *serving.run_deployments()]

    assert built
    assert all(isinstance(d, RunnerDeployment) for d in built)


class _StubThread:
    """Stands in for the real daemon thread `_start_serve_thread` hands back."""

    def is_alive(self) -> bool:
        return True


def test_local_prefect_start_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second `start()` while already serving is a no-op: both serve loops
    are started exactly once, and `is_serving` only flips once they are."""
    # The `prefect`-marker autouse fixture neuters LocalPrefect.start for the
    # rest of this suite; restore the real implementation for this test alone.
    monkeypatch.setattr(serving.LocalPrefect, "start", _REAL_LOCAL_PREFECT_START)
    monkeypatch.setattr(serving, "_configure_ephemeral_prefect", lambda: None)

    calls: list[str] = []

    def fake_start_serve_thread(build, limit, name):
        calls.append(name)
        return _StubThread()

    monkeypatch.setattr(serving, "_start_serve_thread", fake_start_serve_thread)

    local_prefect = serving.LocalPrefect()
    assert local_prefect.is_serving is False

    local_prefect.start()
    local_prefect.start()

    assert calls == ["prefect-serve", "prefect-serve-runs"]
    assert local_prefect.is_serving is True
