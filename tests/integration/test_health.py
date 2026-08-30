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
    # has no auth to bootstrap and no separate snakedispatch to submit to.
    assert body["mode"] == "server"

    # Not `in {"healthy", "degraded"}`, because server mode reports "degraded"
    # exactly when Redis is unreachable (backend/main.py), which is a miswired
    # stack, the one thing this test exists to catch.
    assert body["status"] == "healthy"
    assert body["cache"] == {"status": "healthy", "type": "redis"}
