"""Smoke test proving the harness reaches the stack.

Deliberately anonymous and deliberately thin: what the API grants a session and
refuses without one is test_auth.py's subject, and repeating it here only made
two files answer the same question.
"""

import httpx


def test_health_ok(anon: httpx.Client) -> None:
    health = anon.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] in {"healthy", "degraded"}

    # The suite only makes sense against the server-mode stack: local mode has
    # no auth to bootstrap and no separate snakedispatch to submit to.
    assert health.json()["mode"] == "server"
