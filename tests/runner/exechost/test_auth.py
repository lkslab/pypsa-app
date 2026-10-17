"""Bearer auth: every route but `/health` demands the secret."""

from __future__ import annotations

import pytest

from tests.runner.exechost.helpers import SECRET, client


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-wrong-wrong-wrong"},
        {"Authorization": f"Basic {SECRET}"},
        {"Authorization": SECRET},
    ],
)
async def test_bad_bearer_is_401(headers: dict[str, str]) -> None:
    async with client(headers=headers) as http:
        response = await http.get("/jobs/j", params={"workdir": "/w"})
        call = await http.post(
            "/calls/run",
            json={"argv": ["true"], "cwd": "/", "timeout": 5, "output_cap": 100},
        )

    assert response.status_code == 401
    assert response.json()["error"] == "UnauthorizedError"
    assert call.status_code == 401


async def test_health_needs_no_bearer() -> None:
    async with client(headers={}) as http:
        response = await http.get("/health")

    assert response.status_code == 200
    assert response.json()["runtime"] == "unsafe-process"


async def test_correct_bearer_passes() -> None:
    async with client() as http:
        response = await http.get("/jobs/j", params={"workdir": "/w"})

    assert response.status_code == 404
