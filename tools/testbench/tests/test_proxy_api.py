"""Tests for the app-proxying console routes, over ASGITransport with FakeApp."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import httpx

from tests.fake_app import FakeTurn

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


async def test_figures_route_carries_name_caption_and_media_type(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.script(session_id, [FakeTurn(text="here", figure_ids=["fig-1"])])
    result = await app.state.client.send(session_id, "show me")

    response = await http_client.get(f"/api/sessions/{session_id}/figures")

    assert response.status_code == httpx.codes.OK
    figures = response.json()
    assert len(figures) == 1
    assert figures[0]["figure_id"] == "fig-1"
    assert figures[0]["name"] == "figure"
    assert figures[0]["caption"] == ""
    assert figures[0]["media_type"] == "image/png"
    assert figures[0]["message_id"] == str(result.message_id)


async def test_figure_bytes_route_forwards_content_type_and_body(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.figures[(session_id, "fig-1")] = b"PNGDATA"

    response = await http_client.get(f"/api/sessions/{session_id}/figures/fig-1")

    assert response.status_code == httpx.codes.OK
    assert response.content == b"PNGDATA"
    assert response.headers["content-type"] == "image/png"


async def test_figure_bytes_route_422s_on_non_uuid_session_id(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.get("/api/sessions/not-a-uuid/figures/fig-1")

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY


async def test_figure_bytes_route_rejects_dotdot_segment(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.figures[(session_id, "fig-1")] = b"PNGDATA"

    # %2e%2e survives httpx's own dot-segment normalization (a literal `..`
    # in the call below would be collapsed before the request is even sent),
    # so this reaches the route with a `..` segment intact.
    response = await http_client.get(f"/api/sessions/{session_id}/figures/%2e%2e/fig-1")

    assert response.status_code == httpx.codes.NOT_FOUND


async def test_artifacts_view_reports_content_and_check_verdicts(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.artifacts[(session_id, "specs.yaml")] = "topic: x\n"
    fake.check_errors["pre-bundle"] = (409, "project has no bundle yet")

    response = await http_client.get(f"/api/sessions/{session_id}/artifacts")

    assert response.status_code == httpx.codes.OK
    body = response.json()
    artifacts_by_name = {a["name"]: a["content"] for a in body["artifacts"]}
    assert artifacts_by_name["specs.yaml"] == "topic: x\n"
    assert artifacts_by_name["bundle.yaml"] is None

    checks_by_stage = {c["stage"]: c for c in body["checks"]}
    failed_check = checks_by_stage["pre-bundle"]
    assert failed_check["passed"] is None
    assert failed_check["detail"] == "project has no bundle yet"

    passing_check = checks_by_stage["scoping"]
    assert passing_check["passed"] is True
    assert "report" not in passing_check
    assert passing_check["specs"]["checker"] == "specs"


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


def test_session_figures_lists_project_figure_bundles_with_an_app_link() -> None:
    from testbench.proxy import session_figures

    rows = [
        {
            "id": "m1",
            "parts": {
                "parts": [
                    {
                        "type": "custom-figure",
                        "figure_id": "abc",
                        "project_id": "p1",
                        "title": "Dispatch",
                        "directive": '::figure{id="abc"}',
                    },
                    {
                        "type": "figure",
                        "figure_id": "s1",
                        "name": "shot",
                        "caption": "",
                        "media_type": "image/png",
                    },
                ]
            },
        }
    ]
    figures = session_figures(rows, app_url="http://app")
    assert [f.figure_id for f in figures] == ["abc", "s1"]
    assert figures[0].name == "Dispatch"
    assert figures[0].href == "http://app/projects/p1/figures"
    assert figures[1].href is None
    assert session_figures(rows)[0].href is None
