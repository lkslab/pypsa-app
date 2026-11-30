"""Tests for the app-proxying console routes, over ASGITransport with FakeApp."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import httpx

from tests.fake_app import FakeTurn, chart_part, chart_ref_part

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp


async def _session_id(app: FastAPI, name: str = "s") -> UUID:
    client = app.state.client
    row = await client.create_session(uuid4(), name)
    return UUID(str(row["id"]))


async def test_session_detail_returns_merged_row_and_404s_for_unknown(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    session_id = await _session_id(app)

    response = await http_client.get(f"/api/sessions/{session_id}")

    assert response.status_code == httpx.codes.OK
    assert response.json()["id"] == str(session_id)
    assert response.json()["known_to_app"] is True

    missing = await http_client.get(f"/api/sessions/{uuid4()}")
    assert missing.status_code == httpx.codes.NOT_FOUND


async def test_messages_proxy_returns_fake_rows_verbatim(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.script(session_id, [FakeTurn(text="hello")])
    await app.state.client.send(session_id, "hi")

    response = await http_client.get(f"/api/sessions/{session_id}/messages")

    assert response.status_code == httpx.codes.OK
    roles = [row["role"] for row in response.json()]
    assert roles == ["user", "assistant"]


async def test_messages_proxy_502s_when_app_unreachable(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = testbench_app
    fake.unreachable = True

    response = await http_client.get(f"/api/sessions/{uuid4()}/messages")

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["detail"] == "app unreachable"


async def test_messages_proxy_422s_on_non_uuid_session_id(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.get("/api/sessions/not-a-uuid/messages")

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY


async def test_runs_route_carries_status_and_message_id(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    run_id = uuid4()
    fake.script(session_id, [FakeTurn(text="ran it", run_ids=[run_id])])
    result = await app.state.client.send(session_id, "go")
    fake.set_run_status(run_id, "success")

    response = await http_client.get(f"/api/sessions/{session_id}/runs")

    assert response.status_code == httpx.codes.OK
    runs = response.json()
    assert len(runs) == 1
    assert runs[0]["run_id"] == str(run_id)
    assert runs[0]["status"] == "success"
    assert runs[0]["message_id"] == str(result.message_id)


async def test_runs_route_leaves_status_none_when_run_detail_unavailable(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    run_id = uuid4()
    fake.script(session_id, [FakeTurn(text="ran it", run_ids=[run_id])])
    await app.state.client.send(session_id, "go")
    # run_id is never registered with the fake, so its detail 404s.

    response = await http_client.get(f"/api/sessions/{session_id}/runs")

    assert response.json()[0]["status"] is None


async def test_runs_route_422s_on_non_uuid_session_id(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.get("/api/sessions/not-a-uuid/runs")

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY


async def test_figures_route_lists_chart_parts_and_resolves_no_bytes(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    project_id = uuid4()
    fake.script(
        session_id,
        [
            FakeTurn(
                text="here",
                charts=[
                    chart_part(title="Dispatch", project_id=project_id),
                    chart_ref_part("entry-1", title="Prices", project_id=project_id),
                ],
            )
        ],
    )
    result = await app.state.client.send(session_id, "show me")

    response = await http_client.get(f"/api/sessions/{session_id}/figures")

    assert response.status_code == httpx.codes.OK
    assert response.json() == [
        {
            "kind": "chart",
            "title": "Dispatch",
            "source": "dispatch",
            "message_id": str(result.message_id),
        },
        {
            "kind": "chart-ref",
            "title": "Prices",
            "source": "network/network.nc/entry-1",
            "message_id": str(result.message_id),
        },
    ]


async def test_figure_bytes_route_is_gone(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    session_id = await _session_id(app)

    response = await http_client.get(f"/api/sessions/{session_id}/figures/fig-1")

    assert response.status_code == httpx.codes.NOT_FOUND


async def test_artifacts_view_returns_specs_bundle_and_study_snapshots(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.studies[session_id] = {
        "id": str(uuid4()),
        "stage": "bundle",
        "specs": {"topic": "x"},
        "bundle": {"name": "b"},
        "review": {
            "findings": [
                {"severity": "error", "target": "snapshot", "problem": "no carriers"}
            ],
            "dry_run_ok": False,
            "dry_run_tail": "",
            "plain_summary": "s",
            "outcome": "reviewed",
        },
        "review_current": True,
    }

    response = await http_client.get(f"/api/sessions/{session_id}/artifacts")

    assert response.status_code == httpx.codes.OK
    body = response.json()
    artifacts_by_name = {a["name"]: a["content"] for a in body["artifacts"]}
    assert artifacts_by_name["specs.yaml"] == "topic: x\n"
    assert artifacts_by_name["bundle.yaml"] == "name: b\n"
    assert body["snapshots"] == [
        {
            "stage": stage,
            "review_findings": ["snapshot: no carriers"],
            "dry_run_ok": False,
            "review_current": True,
        }
        for stage in ("scoping", "pre-bundle", "post-oracle")
    ]


async def test_artifacts_view_without_a_study_is_empty(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    session_id = await _session_id(app)

    response = await http_client.get(f"/api/sessions/{session_id}/artifacts")

    body = response.json()
    assert [a["content"] for a in body["artifacts"]] == [None, None]
    assert [snap["review_findings"] for snap in body["snapshots"]] == [[], [], []]


async def test_artifacts_route_422s_on_non_uuid_session_id(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.get("/api/sessions/not-a-uuid/artifacts")

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY


async def test_projects_route_reflects_fake_data(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    project_id = await app.state.client.create_project("demo")

    response = await http_client.get("/api/projects")

    assert response.status_code == httpx.codes.OK
    rows = response.json()
    assert any(row["id"] == str(project_id) for row in rows)


async def test_models_route_reflects_fake_data(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = testbench_app
    fake.agent_state = "ready"
    fake.agent_models = ["model-a", "model-b"]

    response = await http_client.get("/api/models")

    assert response.status_code == httpx.codes.OK
    assert response.json() == {"agent": "ready", "models": ["model-a", "model-b"]}


async def test_projects_route_502s_when_app_unreachable(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = testbench_app
    fake.unreachable = True

    response = await http_client.get("/api/projects")

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["detail"] == "app unreachable"
