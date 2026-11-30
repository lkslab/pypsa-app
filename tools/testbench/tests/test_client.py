"""Tests for AppClient against FakeApp, the harness's protocol double."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest

from testbench.client import (
    AppClient,
    AppError,
    ResumeTimeout,
    TaskFailed,
    TokenTotals,
    TurnInProgress,
    TurnTimeout,
)
from testbench.config import BenchConfig
from tests.fake_app import FakeApp, FakeCheck, FakeTurn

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


async def test_send_folds_text_tools_figures_and_tokens() -> None:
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
                    figure_ids=["fig-1"],
                    tokens=tokens,
                )
            ],
        )
        result = await client.send(session_id, "hi")

    assert result.status == "complete"
    assert result.text == "hello world"
    assert result.tool_calls == ["snakemake"]
    assert result.figure_ids == ["fig-1"]
    assert result.tokens == tokens


async def test_send_still_returns_once_stream_closes_after_change_card() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="done")])
        result = await client.send(session_id, "hi")

    # Client must keep reading past the trailing change-card frame instead of
    # stopping at done.
    frames = fake._frames[result.message_id]
    assert frames[-1][0] == "change-card"
    assert result.text == "done"


async def test_send_reopens_a_stream_the_connection_drops() -> None:
    """A ReadError mid-turn reopens the events stream; the turn ran on."""
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="done")])
        fake.fail_mid_stream(session_id)
        result = await client.send(session_id, "hi")

    assert result.status == "complete"
    assert result.text == "done"


async def test_send_raises_turn_timeout_when_the_stream_never_closes() -> None:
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


async def test_send_raises_app_error_when_events_stream_answers_non_2xx() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        # Unregistered id 404s, mirroring the real events route.
        with pytest.raises(AppError) as exc_info:
            await client._stream_turn(session_id, uuid4())

    assert exc_info.value.status == 404


async def test_wait_for_resume_raises_resume_timeout_when_nothing_arrives() -> None:
    fake = FakeApp()
    config = _config(poll_interval=0.01, run_timeout=0.05)
    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        with pytest.raises(ResumeTimeout):
            await client.wait_for_resume(session_id, set())


async def test_artifact_returns_none_on_404_and_content_on_200() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.artifacts[(session_id, "specs.yaml")] = "topic: x\n"

        assert await client.artifact(session_id, "bundle.yaml") is None
        assert await client.artifact(session_id, "specs.yaml") == "topic: x\n"


async def test_check_returns_passed_and_fail_lines() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.checks["scoping"] = FakeCheck(
            passed=False,
            specs_findings=[
                ("fail", "R1", "missing topic"),
                ("warn", "T1", "low detail"),
                ("fail", "T2", "no owner"),
            ],
            run_prefixes=["base"],
        )
        result = await client.check(session_id, "scoping")

    assert result.stage == "scoping"
    assert result.passed is False
    assert result.specs == ["R1: missing topic", "T2: no owner"]
    assert result.run_prefixes == ["base"]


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
    assert by_id[str(first)]["monitors"] == []
    assert "instructions" in by_id[str(first)]
    assert "created_at" in by_id[str(first)]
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
    assert row["instructions"] == "be terse"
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


async def test_stream_events_yields_every_frame_including_change_card() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(session_id, [FakeTurn(text="hello")])
        message_id = await client.post_message(session_id, "hi")

        frames = [frame async for frame in client.stream_events(session_id, message_id)]

    events = [event for event, _data in frames]
    assert events[-1] == "change-card"
    assert ("text-delta", {"delta": "hello"}) in frames


# phase-0 additions: the routes a persona driver and the evidence writer use


async def test_send_folds_custom_figures_calls_and_report_refs() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="drawn",
                    tool_calls=["plot_network"],
                    custom_figure_ids=["abc123"],
                    report_ids=["11111111-1111-1111-1111-111111111111"],
                )
            ],
        )
        turn = await client.send(session_id, "chart it")

    assert turn.custom_figure_ids == ["abc123"]
    assert turn.report_ids == ["11111111-1111-1111-1111-111111111111"]
    assert [call.name for call in turn.calls] == ["plot_network"]
    assert turn.calls[0].id


async def test_create_session_sends_no_landing_tile() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        row = await client.create_session(uuid4(), "t")
        assert row["study_type"] is None
    assert "study_type" not in json.loads(fake.last_request_body)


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
        assert (await client.session(session_id))["live_message_id"] is not None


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
        assert (await client.session(new_id))["id"] == str(new_id)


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


async def test_upload_network_posts_multipart_and_wait_task_polls_to_success(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.task_polls_needed = 2
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, workflow_timeout=1.0)
    async with AppClient(config, transport=fake.transport) as client:
        project_id = uuid4()
        task_id = await client.upload_network(project_id, network)
        body = await client.wait_task(task_id)

    assert fake.uploads[0][0] == project_id
    assert fake.uploads[0][1] == "net.nc"
    assert body["state"] == "SUCCESS"


async def test_upload_network_retries_the_task_backends_boot_503(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    fake.uploads_starting = 2
    network = tmp_path / "net.nc"
    network.write_bytes(b"\x89HDF-fake")
    config = _config(poll_interval=0.01, app_boot_timeout=2.0)
    async with AppClient(config, transport=fake.transport) as client:
        task_id = await client.upload_network(uuid4(), network)

    assert task_id.startswith("task-")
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


async def test_wait_task_raises_task_failed_on_failure() -> None:
    fake = FakeApp()
    fake.failing_tasks.add("task-x")
    async with AppClient(
        _config(poll_interval=0.01), transport=fake.transport
    ) as client:
        with pytest.raises(TaskFailed):
            await client.wait_task("task-x")


async def test_report_round_trips_through_create_and_get() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        project_id = uuid4()
        created = await client.create_report(project_id, "Review: x", "# hi\n")
        fetched = await client.report(UUID(created["id"]))
    assert fetched["markdown"] == "# hi\n"
    assert fetched["project_id"] == str(project_id)


async def test_figure_bundle_reads_meta_and_figure_json() -> None:
    fake = FakeApp()
    project_id = uuid4()
    fake.project_figures[(project_id, "f1")] = {
        "meta": {"title": "Capacity", "kind": "bars"},
        "figure": {"series": [{"name": "solar", "data": [1, 2]}]},
    }
    async with AppClient(_config(), transport=fake.transport) as client:
        listed = await client.project_figures(project_id)
        meta = await client.figure_meta(project_id, "f1")
        figure = await client.figure_json(project_id, "f1")
    assert listed[0]["id"] == "f1"
    assert meta["title"] == "Capacity"
    assert figure["series"][0]["name"] == "solar"


async def test_call_tools_subagents_and_knowledge_proxy_the_context_routes() -> None:
    fake = FakeApp()
    fake.calls_detail["c1"] = {"id": "c1", "name": "plot_network", "result": {"ok": 1}}
    fake.tools = [{"name": "plot_network", "description": "Draw a chart."}]
    fake.subagents = [{"name": "network_analyst"}]
    fake.knowledge["instructions"] = {"path": "instructions", "text": "You are Bob."}
    async with AppClient(_config(), transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        assert (await client.call(session_id, "c1"))["result"] == {"ok": 1}
        assert (await client.tools(session_id))[0]["name"] == "plot_network"
        assert (await client.subagents(session_id))[0]["name"] == "network_analyst"
        doc = await client.knowledge(session_id, "instructions")
    assert doc["text"] == "You are Bob."


async def test_update_report_sends_the_concurrency_token_and_new_body() -> None:
    fake = FakeApp()
    async with AppClient(_config(), transport=fake.transport) as client:
        created = await client.create_report(uuid4(), "Review: x", "# v1\n")
        updated = await client.update_report(UUID(created["id"]), "Review: x", "# v2\n")
        sent = json.loads(fake.last_request_body)
        fetched = await client.report(UUID(created["id"]))
    assert updated["markdown"] == "# v2\n"
    assert fetched["markdown"] == "# v2\n"
    assert sent["updated_at"] == created["updated_at"]
