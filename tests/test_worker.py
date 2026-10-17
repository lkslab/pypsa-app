"""The server-mode worker entrypoint, with Prefect and the network patched out."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from pypsa_app import worker
from pypsa_app.backend.settings import settings


def test_wait_for_api_returns_once_health_answers(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(worker.API_URL_ENV_VAR, "http://prefect:4200/api")
    with patch("pypsa_app.worker.httpx.get") as get:
        get.return_value = MagicMock(is_success=True)
        worker.wait_for_api(timeout=5)
    assert get.call_args.args[0] == "http://prefect:4200/api/health"


def test_wait_for_api_names_the_env_var_when_unset(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(worker.API_URL_ENV_VAR, raising=False)
    with pytest.raises(RuntimeError, match=worker.API_URL_ENV_VAR):
        worker.wait_for_api()


def test_wait_for_api_gives_up_when_the_client_keeps_failing(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(worker.API_URL_ENV_VAR, "http://prefect:4200/api")
    with (
        patch("pypsa_app.worker.httpx.get", side_effect=httpx.ConnectError("down")),
        pytest.raises(RuntimeError, match="not ready after"),
    ):
        worker.wait_for_api(timeout=0)


def test_main_serves_task_and_run_deployments_with_their_limits():
    with (
        patch("pypsa_app.worker.wait_for_api"),
        patch("pypsa_app.worker.configure_logging"),
        patch("pypsa_app.worker.init_error_tracking"),
        patch("pypsa_app.worker.all_deployments", return_value=["task-dep"]),
        patch("pypsa_app.worker.run_deployments", return_value=["run-dep"]),
        patch("pypsa_app.worker.aserve", new=AsyncMock()) as aserve,
    ):
        worker.main()

    assert aserve.await_count == 2
    by_deployments = {
        call.args: call.kwargs["limit"] for call in aserve.await_args_list
    }
    assert by_deployments == {
        ("task-dep",): settings.worker_concurrency,
        ("run-dep",): settings.run_concurrency,
    }
