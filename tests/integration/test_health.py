"""Smoke test proving the harness reaches the stack and authenticates."""

import httpx


def test_health_ok(api: httpx.Client, anon: httpx.Client) -> None:
    health = anon.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] in {"healthy", "degraded"}

    # The stack under test is the server-mode one, and the api fixture holds a
    # real session cookie for it.
    assert health.json()["mode"] == "server"
    assert anon.get("/api/v1/auth/me").status_code == 401
    assert api.get("/api/v1/auth/me").status_code == 200
