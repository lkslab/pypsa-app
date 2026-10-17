"""What `tasks/serving.py` still does: the ephemeral Prefect environment, the probes.

No flows are served, so the worker probes report healthy and the local wiring
only configures the environment.
"""

import pytest

from pypsa_app.backend.tasks import serving

# Captured at import time, before the autouse fixture in conftest.py neuters
# LocalPrefect.start for the rest of this suite, so the idempotency test below
# can restore the real implementation for itself.
_REAL_LOCAL_PREFECT_START = serving.LocalPrefect.start


def test_local_prefect_start_configures_the_environment_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serving.LocalPrefect, "start", _REAL_LOCAL_PREFECT_START)
    calls: list[None] = []
    monkeypatch.setattr(
        serving, "_configure_ephemeral_prefect", lambda: calls.append(None)
    )

    local_prefect = serving.LocalPrefect()
    local_prefect.start()
    local_prefect.start()

    assert len(calls) == 1


@pytest.mark.parametrize(
    "probe_cls", [serving.LocalWorkerProbe, serving.ServerWorkerProbe]
)
async def test_worker_probes_report_healthy_with_no_served_flows(
    probe_cls: type[serving.LocalWorkerProbe],
) -> None:
    probe = probe_cls()

    assert probe.name == "worker"
    assert await probe.check() == {"status": "healthy", "detail": "no served flows"}
