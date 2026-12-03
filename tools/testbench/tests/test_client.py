"""Tests for AppClient against FakeApp, the harness's protocol double."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
import pytest

from testbench.client import (
    AppClient,
    AppCost,
    AppError,
    ResumeTimeout,
    TaskFailed,
    TokenTotals,
    TurnInProgress,
    TurnTimeout,
    _find_resume,
    cost_of,
)
from testbench.config import BenchConfig
from tests.fake_app import FakeApp, FakeTurn, chart_part, chart_ref_part

if TYPE_CHECKING:
    from pathlib import Path


def _config(**overrides: Any) -> BenchConfig:
    defaults: dict[str, Any] = {
        "app_url": "http://test",
        "app_user": None,
        "app_email": None,
        "app_password": None,
        "poll_interval": 0.01,
        "turn_timeout": 5.0,
        "run_timeout": 1.0,
        "workflow_timeout": 1.0,
    }
    defaults.update(overrides)
    return BenchConfig(**defaults)


async def test_login_is_a_noop_with_auth_off() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        await client.login()
    assert fake.calls == []


async def test_login_performs_setup_then_login_on_409_with_cookie_retained() -> None:
    fake = FakeApp()
    fake.setup_done = True  # simulates a warm stack, where setup already answered 409
    config = _config(
        app_user="alice", app_email="alice@example.com", app_password="secret"
    )
    async with AppClient(config, transport=fake.transport) as client:
        await client.login()
        assert fake.calls == [
            ("POST", "/api/v1/auth/setup"),
            ("POST", "/api/v1/auth/login"),
        ]
        await client.create_project("after-login")
    assert fake.cookie_headers[-1] is not None
    assert "pypsa_session" in fake.cookie_headers[-1]


async def test_send_folds_text_tools_and_tokens() -> None:
    fake = FakeApp()
    tokens = TokenTotals(input=10, output=20, cache_read=1, cache_write=2)
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="hello world",
                    tool_calls=["snakemake"],
                    tokens=tokens,
                )
            ],
        )
        result = await client.send(session_id, "hi")

    assert result.status == "complete"
    assert result.text == "hello world"
    assert result.tool_calls == ["snakemake"]
    assert result.tokens == tokens


async def test_send_raises_turn_timeout_when_the_turn_never_settles() -> None:
    fake = FakeApp()
    config = _config(turn_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.hang_next_events(session_id)
        with pytest.raises(TurnTimeout):
            await client.send(session_id, "hi")


async def test_wait_for_resume_ignores_known_ids_and_returns_new_one() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, run_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])

        old_run = uuid4()
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="assistant reply to the old run",
                    event="Bundle verdict: pass (submission 1)",
                    run_ids=[old_run],
                )
            ],
        )
        known = await client.message_ids(session_id)
        assert len(known) == 2  # the old event row plus its assistant row

        new_run = uuid4()
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="assistant reply to the new run",
                    event="Bundle verdict: pass (submission 2)",
                    run_ids=[new_run],
                )
            ],
        )
        text, run_ids, turn = await client.wait_for_resume(session_id, known)

    # Event text and assistant reply text must not be confused.
    assert text == "Bundle verdict: pass (submission 2)"
    assert turn.text == "assistant reply to the new run"
    assert run_ids == [new_run]


async def test_wait_for_resume_raises_resume_timeout_when_nothing_arrives() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, run_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        with pytest.raises(ResumeTimeout):
            await client.wait_for_resume(session_id, set())


async def test_study_is_none_before_a_study_and_the_view_after() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        assert await client.study(session_id) is None
        fake.studies[session_id] = {"stage": "pre-bundle", "specs": {"topic": "x"}}
        study = await client.study(session_id)
    assert study is not None
    assert study["specs"] == {"topic": "x"}


async def test_ensure_workflow_polls_to_ready_and_treats_409_as_fine() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, workflow_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        project_id = await client.create_project("p")
        fake.delay_workflow(project_id, 2)

        await client.ensure_workflow(project_id)
        assert project_id in fake.workflow_requested

        # A second call hits the already-requested workflow's 409 but still
        # succeeds since it's ready.
        await client.ensure_workflow(project_id)


async def test_non_2xx_response_raises_app_error_with_status() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as exc_info:
            await client.run_status(uuid4())

    assert exc_info.value.status == 404


async def test_list_sessions_lists_every_created_session() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        first = UUID((await client.create_session(project_id, "first"))["id"])
        second = UUID((await client.create_session(project_id, "second"))["id"])

        rows = await client.list_sessions()

    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {str(first), str(second)}
    assert by_id[str(first)]["name"] == "first"
    assert by_id[str(first)]["project_id"] == str(project_id)
    assert "updated_at" in by_id[str(first)]


async def test_messages_is_public_and_lists_stored_rows() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="hello")])
        await client.send(session_id, "hi")

        rows = await client.messages(session_id)

    roles = [row["role"] for row in rows]
    assert roles == ["user", "assistant"]


async def test_create_session_returns_the_full_row() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        row = await client.create_session(
            project_id, "s", model="claude", instructions="be terse"
        )

    assert row["name"] == "s"
    assert row["model"] == "claude"
    assert row["project_id"] == str(project_id)
    assert json.loads(fake.last_request_body)["instructions"] == "be terse"
    assert "created_at" in row
    assert "updated_at" in row


async def test_create_session_omits_name_key_entirely_when_none() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        await client.create_session(uuid4())

    body = json.loads(fake.last_request_body)
    assert "name" not in body


async def test_list_projects_returns_the_data_array() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = await client.create_project("p")

        rows = await client.list_projects()

    assert {row["id"] for row in rows} == {str(project_id)}


async def test_list_projects_requests_a_high_page_limit() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        await client.list_projects()

    assert fake.last_request_params["limit"] == "500"


async def test_version_returns_the_fake_agent_state() -> None:
    fake = FakeApp()
    fake.agent_state = "ready"
    fake.agent_models = ["model-a"]
    async with AppClient(_config(), transport=fake.transport) as client:
        body = await client.version()

    assert body["agent"] == "ready"
    assert body["agent_models"] == ["model-a"]


async def test_run_returns_the_run_detail_and_404s_when_unknown() -> None:
    fake = FakeApp()
    run_id = uuid4()
    fake.set_run_status(run_id, "success")
    async with AppClient(_config(), transport=fake.transport) as client:
        body = await client.run(str(run_id))
        assert body["status"] == "success"

        with pytest.raises(AppError) as exc_info:
            await client.run(str(uuid4()))
    assert exc_info.value.status == 404


async def test_post_message_returns_the_message_id() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="hello")])

        message_id = await client.post_message(session_id, "hi")

    assert isinstance(message_id, UUID)


# phase-0 additions: the routes a persona driver and the evidence writer use


async def test_send_folds_charts_calls_and_report_refs() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="drawn",
                    tool_calls=["plot_network"],
                    charts=[chart_part(title="a"), chart_ref_part("e1", title="b")],
                    report_ids=["11111111-1111-1111-1111-111111111111"],
                )
            ],
        )
        turn = await client.send(session_id, "chart it")

    assert [(c["type"], c["title"]) for c in turn.charts] == [
        ("chart", "a"),
        ("chart-ref", "b"),
    ]
    assert turn.report_ids == ["11111111-1111-1111-1111-111111111111"]
    assert [call.name for call in turn.calls] == ["plot_network"]
    assert turn.calls[0].id


async def test_post_message_raises_turn_in_progress_on_409() -> None:
    fake = FakeApp()
    async with AppClient(
        _config(turn_timeout=0.05), transport=fake.transport
    ) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.hang_next_events(session_id)
        with pytest.raises(TurnTimeout):
            await client.send(session_id, "hi")
        with pytest.raises(TurnInProgress):
            await client.post_message(session_id, "again")
        assert await client.live_message_id(session_id) is not None


async def test_fork_session_registers_the_branch_and_returns_the_view() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        session_id = UUID((await client.create_session(project_id, "s"))["id"])
        message_id = uuid4()
        forked = await client.fork_session(session_id, message_id)
        new_id = UUID(forked["session"]["id"])
        assert new_id != session_id
        assert forked["project"]["id"] != str(project_id)
        assert forked["message_id"] is None
        assert (await client.session_view(new_id))["id"] == str(new_id)


async def test_fork_session_raises_turn_in_progress_on_409() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.hang_next_events(session_id)
        with pytest.raises(TurnTimeout):
            await client.send(session_id, "hi")
        with pytest.raises(TurnInProgress):
            await client.fork_session(session_id, uuid4())


async def test_wait_for_turn_resolves_a_turn_started_elsewhere() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="answer")])
        message_id = await client.post_message(session_id, "hi")
        turn = await client.wait_for_turn(session_id, message_id)
    assert turn.text == "answer"


async def test_configure_assistant_sets_connection_then_stars_the_default() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, workflow_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        await client.configure_assistant(
            "http://llm.test/v1", "secret", ["gpt-main", "gpt-cheap"]
        )

    assert fake.llm_settings == {"base_url": "http://llm.test/v1", "api_key": "secret"}
    assert fake.model_patches[-1] == {
        "id": "gpt-main",
        "enabled": True,
        "default": True,
    }
    assert fake.agent_models[0] == "gpt-main"
    assert "gpt-cheap" in fake.agent_models


async def test_configure_assistant_rejects_an_empty_model_list() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        with pytest.raises(ValueError, match="at least one model"):
            await client.configure_assistant("http://llm.test/v1", "k", [])


async def test_upload_network_posts_multipart_and_returns_the_converting_entry(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        entry = await client.upload_network(project_id, network)

    assert fake.uploads[0][0] == project_id
    assert fake.uploads[0][1] == "net.nc"
    assert entry["state"] == "converting"
    assert entry["name"] == "net"
    assert entry["origin"] == "upload"


async def test_wait_network_polls_the_listing_until_the_entry_is_ready(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.network_polls_needed = 2
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, workflow_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        project_id = uuid4()
        entry = await client.upload_network(project_id, network)
        ready = await client.wait_network(project_id, entry["name"])

    assert ready["state"] == "ready"
    assert ready["name"] == "net"


async def test_wait_network_raises_task_failed_with_the_entry_error(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.failing_networks["net"] = "boom"
    network = tmp_path / "net.nc"
    network.write_bytes(b"x")
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        await client.upload_network(project_id, network)
        with pytest.raises(TaskFailed, match="boom"):
            await client.wait_network(project_id, "net")


async def test_wait_network_times_out_while_the_entry_stays_converting(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.network_polls_needed = 10_000
    network = tmp_path / "net.nc"
    network.write_bytes(b"x")
    config = _config(poll_interval=0.01, workflow_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        project_id = uuid4()
        await client.upload_network(project_id, network)
        with pytest.raises(AppError, match="408"):
            await client.wait_network(project_id, "net")


async def test_upload_network_retries_the_task_backends_boot_503(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.uploads_starting = 2
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, app_boot_timeout=2.0)
    async with AppClient(config, transport=fake.transport) as client:
        entry = await client.upload_network(uuid4(), network)

    assert entry["state"] == "converting"
    assert len(fake.uploads) == 1
    assert fake.uploads_starting == 0


async def test_upload_network_gives_up_on_a_503_past_the_boot_timeout(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.uploads_starting = 100
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, app_boot_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        with pytest.raises(AppError, match="503"):
            await client.upload_network(uuid4(), network)


async def test_topics_lists_the_tiles_of_a_project() -> None:
    fake = FakeApp()
    fake.topics = [{"id": "t1", "title": "Dispatch", "question": "Why?"}]
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        tiles = await client.topics(project_id)
    assert tiles == fake.topics
    assert fake.last_request_params == {"project_id": str(project_id)}


async def test_report_round_trips_through_create_and_get() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        created = await client.create_report(project_id, "Review: x", "# hi\n")
        fetched = await client.report(created["id"])
    assert fetched["markdown"] == "# hi\n"
    assert fetched["project_id"] == str(project_id)


async def test_board_reads_the_figures_of_one_scope() -> None:
    fake = FakeApp()
    fake.set_board("network", "n.nc", [("e1", "dispatch", "Dispatch")])
    async with AppClient(_config(), transport=fake.transport) as client:
        board = await client.board(uuid4(), "network", "n.nc")
    assert board["figures"][0]["entry_id"] == "e1"
    assert board["figures"][0]["definition"]["source"] == "dispatch"
    assert fake.last_request_params == {"scope_id": "n.nc"}


async def test_update_report_sends_the_concurrency_token_and_new_body() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        created = await client.create_report(uuid4(), "Review: x", "# v1\n")
        updated = await client.update_report(UUID(created["id"]), "Review: x", "# v2\n")
        sent = json.loads(fake.last_request_body)
        fetched = await client.report(created["id"])
    assert updated["markdown"] == "# v2\n"
    assert fetched["markdown"] == "# v2\n"
    assert sent["updated_at"] == created["updated_at"]


# the session view carries the turns


async def test_session_view_is_the_agent_session_view_body() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="hello")])
        await client.send(session_id, "hi")

        view = await client.session_view(session_id)

    assert view["id"] == str(session_id)
    assert view["monitors"] == []
    assert isinstance(view["seq"], str)
    assert [row["role"] for row in view["messages"]] == ["user", "assistant"]
    assert view["messages"][1]["status"] == "complete"


async def test_send_waits_out_a_turn_held_queued_for_three_polls() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="at last", queued_polls=3)])
        result = await client.send(session_id, "hi")

    assert result.status == "complete"
    assert result.text == "at last"
    views = [path for method, path in fake.calls if method == "GET"]
    assert len(views) >= 4


async def test_wait_for_turn_polls_a_queued_turn_to_its_end() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="later", queued_polls=2)])
        message_id = await client.post_message(session_id, "hi")
        turn = await client.wait_for_turn(session_id, message_id)

    assert turn.text == "later"


async def test_live_message_id_is_the_last_open_message_and_none_when_settled() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        assert await client.live_message_id(session_id) is None
        fake.script(session_id, [FakeTurn(text="x", queued_polls=5)])
        message_id = await client.post_message(session_id, "hi")
        assert await client.live_message_id(session_id) == message_id


async def test_post_message_409_waits_for_the_live_message_then_retries_once() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="first", queued_polls=2)])
        live = await client.post_message(session_id, "one")
        fake.script(session_id, [FakeTurn(text="second")])
        with pytest.raises(TurnInProgress):
            await client.post_message(session_id, "two")
        assert await client.live_message_id(session_id) == live
        await client.wait_for_turn(session_id, live)
        turn = await client.send(session_id, "two")

    assert turn.text == "second"


async def test_charts_keep_chart_and_chart_ref_parts_in_part_order() -> None:
    fake = FakeApp()
    parts = [
        chart_ref_part("e1", title="first"),
        chart_part(title="second"),
        chart_ref_part("e2", title="third"),
    ]
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="x", charts=parts)])
        turn = await client.send(session_id, "go")

    assert turn.charts == parts


async def test_resume_is_found_only_once_its_paired_reply_is_terminal() -> None:
    event: dict[str, Any] = {
        "id": str(uuid4()),
        "role": "event",
        "status": "complete",
        "parts": {
            "version": 1,
            "parts": [{"type": "text", "text": "Bundle verdict: pass (submission 1)"}],
        },
    }

    def reply(status: str) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "role": "assistant",
            "status": status,
            "parts": {"version": 1, "parts": [{"type": "text", "text": "ok"}]},
        }

    for status in ("queued", "streaming"):
        assert _find_resume([event, reply(status)], set()) is None
    found = _find_resume([event, reply("complete")], set())
    assert found is not None
    assert found[2].text == "ok"


async def test_delete_project_and_session_remove_them_and_treat_404_as_gone() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = await client.create_project("p")
        session_id = UUID((await client.create_session(project_id, "s"))["id"])

        await client.delete_project(project_id)
        await client.admin_delete_session(session_id)
        await client.delete_project(project_id)
        await client.admin_delete_session(session_id)

    assert project_id not in fake.projects
    assert session_id not in fake.sessions


async def test_has_admin_probes_one_row_and_follows_the_account() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        assert await client.has_admin() is True
        assert fake.last_request_params["limit"] == "1"
        fake.admin = False
        assert await client.has_admin() is False


def _auth_config(**overrides: Any) -> BenchConfig:
    return _config(
        app_user="alice",
        app_email="alice@example.com",
        app_password="secret",
        **overrides,
    )


def _logins(fake: FakeApp) -> int:
    return fake.calls.count(("POST", "/api/v1/auth/login"))


async def test_first_request_is_preceded_by_setup_then_login() -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.setup_done = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        assert await client.list_sessions() == []
    assert fake.calls == [
        ("POST", "/api/v1/auth/setup"),
        ("POST", "/api/v1/auth/login"),
        ("GET", "/api/v1/agent/sessions/"),
    ]


async def test_an_expired_session_logs_in_once_and_retries() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await client.create_session(uuid4(), "s")
        before = _logins(fake)
        fake.expire_session()
        rows = await client.list_sessions()
    assert len(rows) == 1
    assert _logins(fake) == before + 1


async def test_concurrent_401s_make_exactly_one_login() -> None:
    fake = FakeApp()
    fake.require_auth = True

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        # Yield first, so all five requests are in flight before any answer.
        await asyncio.sleep(0.01)
        return await fake.handler(request)

    transport = httpx.MockTransport(slow_handler)
    async with AppClient(_auth_config(), transport=transport) as client:
        await client.create_session(uuid4(), "s")
        before = _logins(fake)
        fake.expire_session()
        results = await asyncio.gather(*(client.list_sessions() for _ in range(5)))
    assert all(len(rows) == 1 for rows in results)
    assert _logins(fake) == before + 1


async def test_a_persistent_401_raises_after_one_relogin() -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.setup_done = True
    login = fake._login

    def login_then_expire() -> httpx.Response:
        response = login()
        fake.expire_session()
        return response

    fake._login = login_then_expire  # type: ignore[method-assign]
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as excinfo:
            await client.list_sessions()
    assert excinfo.value.status == 401
    # The lazy first login, then exactly one re-login.
    assert _logins(fake) == 2


async def test_stream_session_relogs_in_and_yields_frames() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="hello")])
        before = _logins(fake)
        fake.expire_session()
        async with client.stream_session(session_id) as frames:
            await client.post_message(session_id, "hi")
            event, _ = await anext(frames)
    assert event
    assert _logins(fake) == before + 1


async def test_admin_sessions_relogs_in_on_401_instead_of_reading_no_admin() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await client.create_session(uuid4(), "s")
        fake.expire_session()
        rows = await client.admin_sessions()
    assert rows is not None
    assert len(rows) == 1


@pytest.mark.parametrize("status", [403, 404])
async def test_admin_sessions_is_none_on_403_and_404(status: int) -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.admin_status_override = status
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        assert await client.admin_sessions() is None


async def test_auth_off_makes_no_login_and_401_raises_without_relogin() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_config(), transport=fake.transport) as client:
        with pytest.raises(AppError) as excinfo:
            await client.list_sessions()
    assert excinfo.value.status == 401
    assert fake.calls == [("GET", "/api/v1/agent/sessions/")]


async def test_version_is_public_and_never_logs_in() -> None:
    fake = FakeApp()
    fake.require_auth = True
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await client.version()
    assert fake.calls == [("GET", "/api/v1/version/")]


async def test_upload_network_resends_the_whole_file_after_a_relogin(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.require_auth = True
    network = tmp_path / "net.nc"
    payload = b"\x89HDF-fake" * 100
    network.write_bytes(payload)
    async with AppClient(_auth_config(), transport=fake.transport) as client:
        await client.list_projects()
        before = _logins(fake)
        fake.expire_session()
        entry = await client.upload_network(uuid4(), network)
    assert entry["name"] == "net"
    assert _logins(fake) == before + 1
    assert len(fake.uploads) == 1
    assert payload in fake.last_request_body


def test_cost_of_reads_the_cost_block_and_converts_to_eur() -> None:
    view = {
        "messages": [],
        "cost": {"amount": 1_500_000, "currency": "EUR", "unpriced": ["gpt-x"]},
    }
    cost = cost_of(view)
    assert cost == AppCost(amount=1_500_000, currency="EUR", unpriced=["gpt-x"])
    assert cost.eur == pytest.approx(1.5)


def test_cost_of_is_none_when_the_app_sends_no_block() -> None:
    assert cost_of({"messages": []}) is None
