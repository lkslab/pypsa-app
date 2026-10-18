"""Smoke test proving the harness reaches the stack.

Deliberately anonymous and deliberately thin. What the API grants a session and
refuses without one is test_auth.py's subject, and repeating it here only made
two files answer the same question.
"""

import httpx


def test_health_ok(anon: httpx.Client) -> None:
    health = anon.get("/health")
    assert health.status_code == 200
    body = health.json()

    # The suite only makes sense against the server-mode stack, since local mode
    # has no auth to bootstrap and no worker to submit runs to.
    assert body["mode"] == "server"

    # Not `in {"healthy", "degraded"}`, a real dependency unreachable on the
    # compose stack is a miswired stack, the one thing this test exists to
    # catch.
    assert body["status"] == "healthy"
    # "unconfined" is informational (an honestly reported unsafe-process
    # runtime), not a failure, so the compose stack's default config answers
    # it here without degrading the overall status.
    assert all(
        check["status"] in {"healthy", "skipped", "unconfined"}
        for check in body["checks"].values()
    )

    # The worker container's heartbeat rows are what the api's probe reads.
    assert body["checks"]["worker"]["status"] == "healthy"
    assert "prefect" not in body["checks"]
