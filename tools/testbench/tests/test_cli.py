"""Tests for the umbrella and batch CLI over FakeApp and a scripted sim model."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

import testbench.evals.cli as cli_module
from testbench.batches import BatchStore
from testbench.cli import main
from testbench.client import AppClient
from testbench.config import BenchConfig
from testbench.evals.cli import _interview_name
from testbench.evals.personas import load_personas, pick
from testbench.evals.pricing import ModelPrice
from testbench.evals.review import Judge
from testbench.evals.sim import SimUser
from testbench.launch import _stop_child
from testbench.triggers import Settings, TriggerStore
from tests.conftest import fidelity_model
from tests.fake_app import FakeApp, FakeTurn, chart_ref_part

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo


def _config() -> BenchConfig:
    return BenchConfig(
        app_url="http://test", app_user=None, app_email=None, app_password=None
    )


def _scripted_sim(config: BenchConfig, replies: list[str]) -> SimUser:
    """A SimUser over a FunctionModel that returns `replies` in call order."""
    it = iter(replies)

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content=next(it))])

    return SimUser(config, model=FunctionModel(function))


def _bundle_turn() -> FakeTurn:
    return FakeTurn(
        text="Bundle ready.",
        tool_calls=["submit_bundle"],
        run_ids=[uuid4()],
    )


# umbrella


def test_main_with_no_subcommand_exits_2() -> None:
    with pytest.raises(SystemExit) as exc_info:
        main([])
    assert exc_info.value.code == 2


def test_testbench_app_url_is_read_and_eval_app_url_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVAL_APP_URL", "http://ignored")
    monkeypatch.setenv("TESTBENCH_APP_URL", "http://used")
    config = BenchConfig()
    assert config.app_url == "http://used"


# serve / up


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_for_lines(path: Path, timeout: float = 2.0) -> None:
    """Poll until `path` holds every line the fake child writes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and len(path.read_text().splitlines()) >= 5:
            return
        time.sleep(0.01)
    pytest.fail(f"fake child never wrote all expected lines to {path}")


def _fake_app_command(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A shell script standing in for `pypsa-app`: records its own pid, the
    `OTEL_EXPORTER_OTLP_ENDPOINT` it was launched with and its argv, then
    sleeps - so the test can assert it was terminated rather than left
    running or restarted."""
    pidfile = tmp_path / "child.pid"
    output = tmp_path / "child.out"
    script = tmp_path / "fake_app.sh"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$$" > "{pidfile}"\n'
        "{\n"
        '  echo "OTEL_EXPORTER_OTLP_ENDPOINT=$OTEL_EXPORTER_OTLP_ENDPOINT"\n'
        '  echo "$@"\n'
        '  echo "TELEMETRY_LEVEL=$TELEMETRY_LEVEL"\n'
        '  echo "TELEMETRY_SALT=$TELEMETRY_SALT"\n'
        '  echo "OTEL_EXPORTER_OTLP_HEADERS=$OTEL_EXPORTER_OTLP_HEADERS"\n'
        f'}} > "{output}"\n'
        "sleep 30\n"
    )
    script.chmod(0o755)
    return script, pidfile, output


def test_up_launches_the_child_with_the_endpoint_and_args_then_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, pidfile, output = _fake_app_command(tmp_path)
    monkeypatch.setenv("TESTBENCH_APP_COMMAND", str(script))
    monkeypatch.setenv("TESTBENCH_RECEIVER_TOKEN", "tok")

    def noop(_config: BenchConfig) -> None:
        _wait_for_lines(output)

    rc = main(["up", "--port", "4999", "--", "~/study", "--no-browser"], server=noop)

    assert rc == 0
    lines = output.read_text().splitlines()
    assert lines[0] == "OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4999"
    assert lines[1] == "~/study --no-browser"
    assert lines[2:] == [
        "TELEMETRY_LEVEL=content",
        "TELEMETRY_SALT=testbench-local",
        "OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20tok",
    ]
    pid = int(pidfile.read_text().strip())
    assert not _process_alive(pid)


def test_up_terminates_the_child_when_the_server_raises_keyboard_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, pidfile, output = _fake_app_command(tmp_path)
    monkeypatch.setenv("TESTBENCH_APP_COMMAND", str(script))

    def interrupt(_config: BenchConfig) -> None:
        _wait_for_lines(output)
        raise KeyboardInterrupt

    rc = main(["up", "--", "~/study"], server=interrupt)

    assert rc == 0
    pid = int(pidfile.read_text().strip())
    assert not _process_alive(pid)


def test_up_reports_the_childs_exit_code_when_it_exits_before_the_server_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers both the early-exit-child path (`_stop_child` terminating a
    child that already exited) and the `app exited with code N` stderr line."""
    script = tmp_path / "quick_exit.sh"
    script.write_text("#!/bin/sh\nexit 7\n")
    script.chmod(0o755)
    monkeypatch.setenv("TESTBENCH_APP_COMMAND", str(script))

    def slow_server(_config: BenchConfig) -> None:
        time.sleep(1.0)  # give the child time to exit before `up` stops it

    rc = main(["up"], server=slow_server)

    assert rc == 0
    assert "app exited with code 7" in capsys.readouterr().err


def test_up_exits_2_with_a_config_error_when_the_app_command_cannot_be_launched(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TESTBENCH_APP_COMMAND", "no-such-command-anywhere")

    rc = main(["up"], server=lambda _config: None)

    assert rc == 2
    assert "config error" in capsys.readouterr().err


def test_stop_child_kills_on_a_second_keyboard_interrupt_during_the_grace_wait() -> (
    None
):
    child = subprocess.Popen(["sleep", "30"])
    real_wait = child.wait
    calls = 0

    def flaky_wait(timeout: float | None = None) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise KeyboardInterrupt
        return real_wait()

    child.wait = flaky_wait  # type: ignore[method-assign]

    _stop_child(child)

    assert calls == 2
    assert child.returncode is not None


def test_serve_hands_the_recorder_a_config_with_the_flagged_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[BenchConfig] = []

    def recorder(config: BenchConfig) -> None:
        seen.append(config)

    rc = main(["serve", "--port", "1"], server=recorder)

    assert rc == 0
    assert len(seen) == 1
    assert seen[0].port == 1


def test_invalid_testbench_port_exits_2_with_a_config_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TESTBENCH_PORT", "not-an-int")

    rc = main(["serve"])

    assert rc == 2
    assert "config error" in capsys.readouterr().err


# list


def test_list_prints_every_packaged_candidate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["evals", "list"])

    assert rc == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line]
    candidates = load_personas()
    assert len(lines) == len(candidates)
    for cand in candidates:
        assert f"{cand.kind}\t{cand.key}\t" in out
        if cand.topic:
            assert cand.topic in out
        if cand.country:
            assert cand.country in out


def test_list_marks_followup_candidates_as_scripted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    main(["evals", "list"])
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    for cand in load_personas():
        prefix = f"{cand.kind}\t{cand.key}\t"
        line = next(line for line in lines if line.startswith(prefix))
        assert ("scripted" in line) is bool(cand.followup)


# run


def test_run_n1_until_bundle_writes_four_files_and_summary_and_exits_0(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    turn = _bundle_turn()
    fake.script(session_id, [turn])

    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["Please help me plan a study."])

    rc = main(
        [
            "evals",
            "run",
            "--kind",
            "study",
            "--n",
            "1",
            "--until",
            "bundle",
            "--batch",
            "b1",
            "--results",
            str(tmp_path),
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0
    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    name = _interview_name("b1", cand)
    interview_dir = tmp_path / "b1" / name
    assert (interview_dir / "outcome.json").exists()
    assert (interview_dir / "dialog.txt").exists()
    assert (interview_dir / "driver.log").exists()

    summary = json.loads((tmp_path / "b1" / "summary.json").read_text())
    assert summary["batch"] == "b1"
    assert summary["interviews"][name] == "complete"

    outcome = json.loads((interview_dir / "outcome.json").read_text())
    assert outcome["status"] == "complete"
    assert outcome["batch"] == "b1"


def test_a_fidelity_hit_lands_as_sim_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli_module, "FIDELITY_MODEL", fidelity_model(("quit_early", "contradicted"))
    )
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [_bundle_turn()])
    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["Please help me plan a study."])

    rc = main(
        [
            *("evals", "run", "--kind", "study", "--n", "1", "--until", "bundle"),
            *("--batch", "b1", "--results", str(tmp_path)),
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0  # capability tier does not gate
    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    interview_dir = tmp_path / "b1" / _interview_name("b1", cand)
    outcome = json.loads((interview_dir / "outcome.json").read_text())
    assert outcome["status"] == "sim-error"
    assert outcome["error"] == "sim fidelity: quit_early, contradicted"
    fidelity = json.loads((interview_dir / "fidelity.json").read_text())
    assert fidelity["quit_early"]["verdict"] == "yes"
    summary = json.loads((tmp_path / "b1" / "summary.json").read_text())
    assert summary["counts"] == {"sim-error": 1}
    assert summary["tiers"]["capability"]["sim_error"] == 1


def test_a_budget_skipped_interview_is_not_fidelity_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    judged: list[object] = []

    async def record(*args: object, **_kwargs: object) -> None:
        judged.append(args)

    monkeypatch.setattr(cli_module, "_judge_fidelity", record)
    monkeypatch.setattr(cli_module.Budget, "exhausted", lambda _self: True)
    config = _config()
    client = AppClient(config, transport=FakeApp().transport)

    main(
        [
            *("evals", "run", "--kind", "study", "--n", "1", "--budget-eur", "1"),
            *("--batch", "b1", "--results", str(tmp_path)),
        ],
        client=client,
        sim=_scripted_sim(config, []),
    )

    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    interview_dir = tmp_path / "b1" / _interview_name("b1", cand)
    outcome = json.loads((interview_dir / "outcome.json").read_text())
    assert outcome["status"] == "budget"
    assert judged == []
    assert not (interview_dir / "fidelity.json").exists()


def test_run_exits_0_for_a_stalled_capability_interview_and_writes_the_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A negative cap stalls on the first oracle attempt regardless of the
    # interview's randomly-drawn closure bonus (0 or +1).
    monkeypatch.setenv("TESTBENCH_MAX_ORACLE", "-1")

    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [_bundle_turn()])

    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["Go ahead and run it."])

    rc = main(
        [
            "evals",
            "run",
            "--kind",
            "study",
            "--until",
            "results",
            "--n",
            "1",
            "--batch",
            "b2",
            "--results",
            str(tmp_path),
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0
    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    name = _interview_name("b2", cand)
    outcome = json.loads((tmp_path / "b2" / name / "outcome.json").read_text())
    assert outcome["status"] == "stalled"
    summary = json.loads((tmp_path / "b2" / "summary.json").read_text())
    assert summary["tiers"]["capability"] == {
        "passed": 0,
        "failed": 1,
        "sim_error": 0,
        "infra": 0,
    }
    assert summary["rows"][0]["tier"] == "capability"
    assert summary["rows"][0]["passed"] is False
    digest = (tmp_path / "b2" / "digest.md").read_text()
    assert "## capability" in digest
    assert "pass rate: 0%" in digest


def _run_failing_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, gate: bool, batch: str
) -> int:
    monkeypatch.setenv("TESTBENCH_MAX_ORACLE", "-1")
    real = load_personas
    monkeypatch.setattr(
        cli_module,
        "load_personas",
        lambda: [p.model_copy(update={"tier": "regression"}) for p in real()],
    )
    if gate:
        TriggerStore(BenchConfig().db_path).put_settings(
            Settings(k=1, threshold=1.0), BenchConfig().priced_models()
        )
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [_bundle_turn()])
    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["Go ahead and run it."])

    rc = main(
        [
            *("evals", "run", "--kind", "study", "--until", "results", "--n", "1"),
            *("--batch", batch, "--results", str(tmp_path)),
        ],
        client=client,
        sim=sim,
    )

    summary = json.loads((tmp_path / batch / "summary.json").read_text())
    assert summary["tiers"]["regression"]["failed"] == 1
    return rc


def test_run_exits_1_when_the_regression_gate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run_failing_regression(tmp_path, monkeypatch, gate=True, batch="b4") == 1


def test_gate_is_inert_without_k_and_the_digest_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc = _run_failing_regression(tmp_path, monkeypatch, gate=False, batch="b4i")
    assert rc == 0
    digest = (tmp_path / "b4i" / "digest.md").read_text()
    assert "gate: inert (k or threshold unset)" in digest


def test_aa_runs_twice_the_trials_and_the_digest_has_the_aa_section(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    rc = _run_chat(
        tmp_path,
        fake,
        ["--aa", "--trials", "2", "--workers", "1"],
        ["hello", "DONE"] * 4,
        4,
    )

    assert rc == 0
    dirs = sorted(p for p in (tmp_path / "pin").iterdir() if p.is_dir())
    assert [p.name.rsplit("-", 1)[1] for p in dirs] == ["t0", "t1", "t2", "t3"]
    digest = (tmp_path / "pin" / "digest.md").read_text()
    assert "## A/A" in digest
    assert "noise floor" in digest
    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["aa"] is True
    store = BatchStore(BenchConfig().db_path)
    try:
        row = store.batch_row("pin")
        assert row is not None
        assert row.aa
    finally:
        store.close()


def test_only_with_an_unknown_key_exits_2() -> None:
    rc = main(["evals", "run", "--only", "not-a-real-candidate-key"])

    assert rc == 2


def test_workers_two_completes_three_scripted_interviews_and_actually_overlaps(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    session_ids = [uuid4() for _ in range(3)]
    for session_id in session_ids:
        fake.queue_session_id(session_id)
        fake.script(session_id, [_bundle_turn()])

    # Wraps FakeApp's handler to count in-flight requests, proving
    # --workers actually bounds concurrency instead of a no-op semaphore.
    in_flight = 0
    max_in_flight = 0

    async def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.01)
            return await fake.handler(request)
        finally:
            in_flight -= 1

    config = _config()
    client = AppClient(config, transport=httpx.MockTransport(counting_handler))
    sim = _scripted_sim(config, ["hello", "hello", "hello"])

    rc = main(
        [
            "evals",
            "run",
            "--kind",
            "study",
            "--n",
            "3",
            "--until",
            "bundle",
            "--workers",
            "2",
            "--study-workers",
            "2",
            "--batch",
            "b3",
            "--results",
            str(tmp_path),
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0
    summary = json.loads((tmp_path / "b3" / "summary.json").read_text())
    assert len(summary["interviews"]) == 3
    assert all(status == "complete" for status in summary["interviews"].values())
    assert 1 < max_in_flight <= 2


def test_batch_id_round_trips_through_the_flag(tmp_path: Path) -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [_bundle_turn()])

    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["hello"])

    rc = main(
        [
            "evals",
            "run",
            "--kind",
            "study",
            "--n",
            "1",
            "--until",
            "bundle",
            "--batch",
            "my-custom-batch",
            "--results",
            str(tmp_path),
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0
    assert (tmp_path / "my-custom-batch" / "summary.json").exists()
    summary = json.loads((tmp_path / "my-custom-batch" / "summary.json").read_text())
    assert summary["batch"] == "my-custom-batch"


def _run_single_and_read_closure(
    results_root: Path, subdir: str, batch: str, *, seed: str | None = None
) -> str:
    """Runs one --until bundle interview under `batch`/`seed`, returns its closure."""
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [_bundle_turn()])
    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["hello"])

    results_dir = results_root / subdir
    args = [
        "evals",
        "run",
        "--kind",
        "study",
        "--n",
        "1",
        "--until",
        "bundle",
        "--batch",
        batch,
        "--results",
        str(results_dir),
    ]
    if seed is not None:
        args += ["--seed", seed]
    rc = main(args, client=client, sim=sim)
    assert rc == 0

    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    name = _interview_name(batch, cand)
    outcome = json.loads((results_dir / batch / name / "outcome.json").read_text())
    return str(outcome["closure"])


def test_seed_makes_a_replay_under_a_fresh_batch_draw_the_same_closure(
    tmp_path: Path,
) -> None:
    baseline = _run_single_and_read_closure(tmp_path, "run-a", batch="b1")
    replay = _run_single_and_read_closure(tmp_path, "run-b", batch="b2", seed="b1")

    assert replay == baseline


def test_one_interviews_write_failure_does_not_sink_its_siblings(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    session_ids = [uuid4(), uuid4()]
    for session_id in session_ids:
        fake.queue_session_id(session_id)
        fake.script(session_id, [_bundle_turn()])

    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["hello", "hello"])

    cands = pick(load_personas(), kinds=["study"], n=2)
    failing_name = _interview_name("bfail", cands[0])
    other_name = _interview_name("bfail", cands[1])

    real_write_dialog = cli_module.write_dialog

    def flaky_write_dialog(directory: Path, dialog: object) -> None:
        if directory.name == failing_name:
            msg = "disk exploded"
            raise RuntimeError(msg)
        real_write_dialog(directory, dialog)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(cli_module, "write_dialog", flaky_write_dialog)

        rc = main(
            [
                "evals",
                "run",
                "--kind",
                "study",
                "--n",
                "2",
                "--until",
                "bundle",
                "--batch",
                "bfail",
                "--results",
                str(tmp_path),
            ],
            client=client,
            sim=sim,
        )

    # the write failure is best-effort and does not change either
    # interview's own recorded status, so the batch still exits 0
    assert rc == 0
    summary = json.loads((tmp_path / "bfail" / "summary.json").read_text())
    assert len(summary["interviews"]) == 2
    assert all(status == "complete" for status in summary["interviews"].values())

    # write_outcome ran before the flaky write_dialog, so the failing
    # interview's own outcome.json still landed
    assert (tmp_path / "bfail" / failing_name / "outcome.json").exists()
    assert not (tmp_path / "bfail" / failing_name / "dialog.txt").exists()

    # the sibling interview was never cancelled by the other's exception
    assert (tmp_path / "bfail" / other_name / "outcome.json").exists()
    assert (tmp_path / "bfail" / other_name / "dialog.txt").exists()


# chat kinds, launch and browse


def test_run_concept_persona_writes_turns_metrics_and_report(tmp_path: Path) -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    report_id = uuid4()
    fake.reports[report_id] = {
        "id": str(report_id),
        "name": "Merit order",
        "markdown": 'gist\n\n::chart{source="statistics"}\n',
    }
    fake.script(
        session_id,
        [
            FakeTurn(
                text="Cheapest plants run first.",
                tool_calls=["create_figure"],
                charts=[chart_ref_part("f1")],
                report_ids=[str(report_id)],
            )
        ],
    )

    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["Why does gas set the price?", "DONE"])
    rc = main(
        [
            "evals",
            "run",
            "--kind",
            "concept",
            "--only",
            "merit-order",
            "--batch",
            "b5",
            "--results",
            str(tmp_path),
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0
    interview_dir = tmp_path / "b5" / "b5-concept-merit-order"
    outcome = json.loads((interview_dir / "outcome.json").read_text())
    assert outcome["kind"] == "concept"
    assert outcome["status"] == "complete"
    assert outcome["seeded"] is False
    assert outcome["report_ids"] == [str(report_id)]
    assert outcome["charts"] == 1
    assert outcome["metrics"]["tool_calls"] == {"create_figure": 1}
    assert outcome["metrics"]["report_charts"] == 1
    assert outcome["metrics"]["must_not_hits"] == []
    turns = (interview_dir / "dialog.jsonl").read_text().splitlines()
    assert len(turns) == 1
    assert json.loads(turns[0])["charts"] == 1
    assert (
        (interview_dir / "project_report.md").read_text().startswith("## Merit order")
    )
    assert (tmp_path / "b5" / "manifest.json").exists()
    index = (tmp_path / "b5" / "index.html").read_text()
    assert "b5-concept-merit-order" in index
    manifest = json.loads((tmp_path / "b5" / "manifest.json").read_text())
    assert manifest["launched"] is False
    assert manifest["kinds"] == ["concept"]
    assert fake.workflow_requested == set()


def test_run_with_launch_refuses_without_assistant_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TESTBENCH_ASSISTANT_FROM_DATA_DIR", str(tmp_path / "nowhere"))
    rc = main(
        ["evals", "run", "--launch", "--kind", "concept", "--results", str(tmp_path)]
    )
    assert rc == 2
    assert "TESTBENCH_ASSISTANT_BASE_URL" in capsys.readouterr().err


def test_run_with_launch_refuses_an_unbuilt_frontend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TESTBENCH_ASSISTANT_BASE_URL", "http://llm/v1")
    monkeypatch.setenv("TESTBENCH_ASSISTANT_MODELS", "m")
    monkeypatch.setenv("TESTBENCH_APP_REPO", str(tmp_path))
    rc = main(
        ["evals", "run", "--launch", "--kind", "concept", "--results", str(tmp_path)]
    )
    assert rc == 2
    assert "frontend bundle" in capsys.readouterr().err


def test_launch_cannot_be_combined_with_an_injected_client(tmp_path: Path) -> None:
    config = _config()
    client = AppClient(config, transport=FakeApp().transport)
    rc = main(
        ["evals", "run", "--launch", "--kind", "concept", "--results", str(tmp_path)],
        client=client,
        sim=_scripted_sim(config, []),
    )
    assert rc == 2


def test_browse_refuses_a_batch_without_a_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["evals", "browse", "nope", "--results", str(tmp_path)])
    assert rc == 2
    assert "manifest" in capsys.readouterr().err


def test_browse_boots_the_data_dir_and_rewrites_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import testbench.evals.cli as cli_module

    batch_dir = tmp_path / "b6"
    (batch_dir / "app").mkdir(parents=True)
    manifest = {"batch": "b6", "started_at": "2026-01-01T00:00:00Z", "launched": True}
    (batch_dir / "manifest.json").write_text(json.dumps(manifest))
    (batch_dir / "summary.json").write_text(
        json.dumps(
            {
                "batch": "b6",
                "interviews": {},
                "counts": {},
                "tokens": {},
                "sim_tokens": {},
                "rows": [],
            }
        )
    )
    script = tmp_path / "fake_app.py"
    script.write_text(
        "import json, sys\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "port = int(sys.argv[sys.argv.index('--port') + 1])\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers()\n"
        "        self.wfile.write(json.dumps({'agent': 'ready'}).encode())\n"
        "    def log_message(self, *a): pass\n"
        "HTTPServer(('127.0.0.1', port), H).serve_forever()\n"
    )
    monkeypatch.setenv("TESTBENCH_APP_COMMAND", f"python3 {script}")
    monkeypatch.setenv("TESTBENCH_APP_REPO", str(tmp_path))
    monkeypatch.setattr(cli_module, "WAIT", lambda _instance: None)

    rc = main(["evals", "browse", "b6", "--results", str(tmp_path), "--port", "0"])

    assert rc == 0
    err = capsys.readouterr().err
    assert "app: http://127.0.0.1:" in err
    assert "127.0.0.1" in (batch_dir / "index.html").read_text()


def test_sim_config_falls_back_to_the_assistants_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from testbench.evals.instance import sim_config

    monkeypatch.setenv("TESTBENCH_ASSISTANT_BASE_URL", "http://llm/v1")
    monkeypatch.setenv("TESTBENCH_ASSISTANT_API_KEY", "k")
    monkeypatch.setenv("TESTBENCH_ASSISTANT_MODELS", "main,cheap")
    config = BenchConfig()
    resolved = sim_config(config)
    assert resolved.sim_base_url == "http://llm/v1"
    assert resolved.sim_api_key == "k"
    assert resolved.sim_model == "main"

    monkeypatch.setenv("TESTBENCH_SIM_MODEL", "judge-x")
    assert sim_config(BenchConfig()).sim_model == "judge-x"

    monkeypatch.setenv("TESTBENCH_SIM_API_KEY", "own")
    monkeypatch.setenv("TESTBENCH_SIM_BASE_URL", "http://sim/v1")
    own = sim_config(BenchConfig())
    assert own.sim_base_url == "http://sim/v1"
    assert own.sim_api_key == "own"


def test_run_resolves_a_relative_results_dir_before_launching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app and the recorder run with the app repo as cwd, so a relative
    results dir must be made absolute before it reaches them."""
    monkeypatch.chdir(tmp_path)
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="ok")])
    config = _config()
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, ["hi", "DONE"])

    rc = main(
        [
            "evals",
            "run",
            "--kind",
            "concept",
            "--n",
            "1",
            "--batch",
            "b7",
            "--results",
            "rel",
        ],
        client=client,
        sim=sim,
    )

    assert rc == 0
    manifest = json.loads((tmp_path / "rel" / "b7" / "manifest.json").read_text())
    assert manifest["args"]["results"] == "rel"
    assert (tmp_path / "rel" / "b7" / "summary.json").exists()


def test_browse_no_longer_takes_a_mode(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["evals", "browse", "b6", "--mode", "scenario"])
    assert "--mode" in capsys.readouterr().err


def _run_chat(
    tmp_path: Path,
    fake: FakeApp,
    extra: list[str],
    replies: list[str],
    trials: int = 1,
    assistant_cost: int | None = None,
) -> int:
    config = _config()
    for _ in range(trials):
        session_id = uuid4()
        fake.queue_session_id(session_id)
        if assistant_cost is not None:
            fake.set_session_cost(session_id, assistant_cost)
        fake.script(session_id, [FakeTurn(text="Cheapest plants run first.")])
    client = AppClient(config, transport=fake.transport)
    return main(
        [
            *("evals", "run", "--kind", "concept", "--n", "1", "--batch", "pin"),
            *("--results", str(tmp_path), *extra),
        ],
        client=client,
        sim=_scripted_sim(config, replies),
    )


def test_manifest_is_pinned_from_the_version_endpoint(tmp_path: Path) -> None:
    fake = FakeApp()
    fake.app_version = "1.0.dev3+g1a2b3c4"
    _run_chat(tmp_path, fake, [], ["hello", "DONE"])

    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["app_commit"] == "1a2b3c4"
    assert manifest["assistant_model"] == "gpt-test"
    assert manifest["sim_model"]
    assert manifest["judge_model"] == manifest["sim_model"]
    assert manifest["testbench_version"]


def test_flags_override_the_pinned_app_commit_and_model(tmp_path: Path) -> None:
    fake = FakeApp()
    fake.app_version = "1.0+gdead"
    _run_chat(
        tmp_path,
        fake,
        ["--app-commit", "cafe", "--assistant-model", "other"],
        ["hello", "DONE"],
    )

    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["app_commit"] == "cafe"
    assert manifest["assistant_model"] == "other"


def test_a_session_on_another_model_is_recorded_infra(tmp_path: Path) -> None:
    fake = FakeApp()
    fake.session_model = "drifted"
    _run_chat(tmp_path, fake, [], ["hello", "DONE"])

    [interview_dir] = [p for p in (tmp_path / "pin").iterdir() if p.is_dir()]
    outcome = json.loads((interview_dir / "outcome.json").read_text())
    assert outcome["status"] == "infra"
    assert outcome["error"] == (
        "assistant model drifted differs from the manifest's gpt-test"
    )
    assert outcome["passed"] is None
    assert outcome["trial_key"]


def test_trials_run_each_persona_n_times_under_distinct_keys(tmp_path: Path) -> None:
    fake = FakeApp()
    _run_chat(tmp_path, fake, ["--trials", "2"], ["hello", "DONE"] * 2, 2)

    dirs = sorted(p for p in (tmp_path / "pin").iterdir() if p.is_dir())
    assert [p.name.rsplit("-", 1)[1] for p in dirs] == ["t0", "t1"]
    outcomes = [json.loads((p / "outcome.json").read_text()) for p in dirs]
    assert [o["trial_index"] for o in outcomes] == [0, 1]
    assert outcomes[0]["trial_key"] != outcomes[1]["trial_key"]


def test_reuse_runs_no_interview_for_a_recorded_trial(tmp_path: Path) -> None:
    fake = FakeApp()
    _run_chat(tmp_path, fake, [], ["hello", "DONE"])
    sessions_before = len(fake.session_records)

    code = _run_chat(
        tmp_path,
        fake,
        ["--batch", "again", "--reuse"],
        [],
        trials=0,
    )

    assert code == 0
    assert len(fake.session_records) == sessions_before
    assert not [p for p in (tmp_path / "again").iterdir() if p.is_dir()]
    store = BatchStore(BenchConfig().db_path)
    try:
        [row] = store.rows("again")
        [origin] = store.rows("pin")
    finally:
        store.close()
    assert row.reused is True
    assert row.trial_id == origin.trial_id
    assert row.status == origin.status
    assert row.interview != origin.interview


def test_a_run_records_its_interview_in_the_store(tmp_path: Path) -> None:
    _run_chat(tmp_path, FakeApp(), [], ["hello", "DONE"])

    store = BatchStore(BenchConfig().db_path)
    try:
        [row] = store.rows("pin")
        membership = store.membership()
    finally:
        store.close()
    assert row.reused is False
    assert row.status == "complete"
    assert row.trial_key
    assert row.judges["fidelity"]
    assert membership[row.session_id].interview == row.interview


def _put_prices(prices: dict[str, ModelPrice]) -> None:
    store = TriggerStore(BenchConfig().db_path)
    store.put_settings(Settings(prices=prices), BenchConfig().priced_models())


def _price(rate: float) -> ModelPrice:
    return ModelPrice(input=rate, output=rate, cache_read=rate, cache_write=rate)


def _review_model() -> FunctionModel:
    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = {
            "goal_met": True,
            "scores": {"correctness": 4},
            "hidden_detail_handling": "none",
            "narrative": "Fine.",
        }
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)]
        )

    return FunctionModel(function)


def test_judge_tokens_add_the_fidelity_and_review_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli_module,
        "Judge",
        lambda config: Judge(config, model=_review_model()),
    )
    _run_chat(tmp_path, FakeApp(), ["--review"], ["hello", "DONE"])

    interview_dir = next(p.parent for p in (tmp_path / "pin").glob("*/review.json"))
    review = json.loads((interview_dir / "review.json").read_text())["usage"]
    fidelity = json.loads((interview_dir / "fidelity.json").read_text())["usage"]
    assert review["input"] > 0
    assert fidelity["input"] > 0
    store = BatchStore(BenchConfig().db_path)
    try:
        [row] = store.rows("pin")
    finally:
        store.close()
    assert row.judge_tokens.input == review["input"] + fidelity["input"]
    assert row.judge_tokens.output == review["output"] + fidelity["output"]


def test_a_priced_run_records_judge_tokens_and_the_summed_cost(
    tmp_path: Path,
) -> None:
    sim_model = BenchConfig().sim_model
    _put_prices({"gpt-test": _price(1000.0), sim_model: _price(1000.0)})
    _run_chat(tmp_path, FakeApp(), [], ["hello", "DONE"], assistant_cost=1_500_000)

    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert set(manifest["prices"]) == {sim_model}
    store = BatchStore(BenchConfig().db_path)
    try:
        [row] = store.rows("pin")
    finally:
        store.close()
    assert row.judge_tokens.input > 0
    assert row.cost_parts is not None
    parts = row.cost_parts
    assert parts.assistant == pytest.approx(1.5)
    assert parts.sim is not None
    assert parts.judge is not None
    assert parts.unpriced == []
    assert row.cost_eur == pytest.approx(
        parts.assistant + parts.sim + parts.judge + (parts.core_hours or 0.0)
    )
    assert "unpriced: none" in (tmp_path / "pin" / "digest.md").read_text()


def test_an_instance_billing_in_another_currency_refuses_the_batch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeApp()
    fake.currency = "USD"
    code = _run_chat(tmp_path, fake, [], ["hello", "DONE"])

    assert code == 2
    assert (
        "instance bills in USD, the testbench's eur columns and caps need EUR"
        in capsys.readouterr().err
    )
    store = BatchStore(BenchConfig().db_path)
    try:
        assert store.rows("pin") == []
    finally:
        store.close()


def test_the_manifest_records_the_instance_currency(tmp_path: Path) -> None:
    _run_chat(tmp_path, FakeApp(), [], ["hello", "DONE"])
    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["currency"] == "EUR"


def test_an_unpriced_sim_model_leaves_its_part_empty_and_the_digest_names_it(
    tmp_path: Path,
) -> None:
    _put_prices({"gpt-test": _price(1000.0)})
    _run_chat(tmp_path, FakeApp(), [], ["hello", "DONE"], assistant_cost=1_000_000)

    sim_model = BenchConfig().sim_model
    store = BatchStore(BenchConfig().db_path)
    try:
        [row] = store.rows("pin")
    finally:
        store.close()
    assert row.cost_parts is not None
    assert row.cost_parts.sim is None
    assert row.cost_parts.assistant is not None
    assert sim_model in row.cost_parts.unpriced
    digest = (tmp_path / "pin" / "digest.md").read_text()
    assert f"unpriced: {sim_model}" in digest


def _summary(tmp_path: Path, batch: str = "pin") -> dict[str, Any]:
    data: dict[str, Any] = json.loads((tmp_path / batch / "summary.json").read_text())
    return data


def _two_interviews(tmp_path: Path, flags: list[str]) -> dict[str, Any]:
    _run_chat(
        tmp_path,
        FakeApp(),
        ["--n", "2", "--workers", "1", *flags],
        ["hello", "DONE", "hello", "DONE"],
        trials=2,
    )
    return _summary(tmp_path)


def test_a_token_cap_stops_new_interviews_after_the_first(tmp_path: Path) -> None:
    summary = _two_interviews(tmp_path, ["--token-cap", "1"])

    assert sorted(summary["interviews"].values()) == ["budget", "complete"]
    [skipped] = [r for r in summary["rows"] if r["status"] == "budget"]
    assert "token cap reached" in skipped["error"]
    assert summary["caps"]["token_cap"] == 1
    assert summary["caps"]["tokens"] > 1
    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["token_cap"] == 1
    assert manifest["eur_cap"] is None


def test_an_eur_cap_stops_new_interviews_after_the_first(tmp_path: Path) -> None:
    sim_model = BenchConfig().sim_model
    _put_prices({"gpt-test": _price(1000.0), sim_model: _price(1000.0)})
    summary = _two_interviews(tmp_path, ["--eur-cap", "0.0001"])

    assert sorted(summary["interviews"].values()) == ["budget", "complete"]
    [skipped] = [r for r in summary["rows"] if r["status"] == "budget"]
    assert "EUR cap reached" in skipped["error"]
    assert summary["caps"]["eur_cap"] == 0.0001
    assert summary["caps"]["eur"] > 0.0001


def test_reused_trials_add_nothing_to_the_caps(tmp_path: Path) -> None:
    _run_chat(tmp_path, FakeApp(), [], ["hello", "DONE"])

    _run_chat(
        tmp_path,
        FakeApp(),
        ["--batch", "again", "--reuse", "--n", "1", "--token-cap", "1"],
        [],
        trials=0,
    )

    summary = _summary(tmp_path, "again")
    assert summary["caps"]["tokens"] == 0
    assert list(summary["interviews"].values()) == ["complete"]


def test_no_caps_are_recorded_as_none(tmp_path: Path) -> None:
    _run_chat(tmp_path, FakeApp(), [], ["hello", "DONE"])

    summary = _summary(tmp_path)
    assert summary["caps"]["token_cap"] is None
    assert summary["caps"]["eur_cap"] is None


def test_tier_runs_only_that_tier(tmp_path: Path) -> None:
    code = _run_chat(tmp_path, FakeApp(), ["--tier", "capability"], ["hello", "DONE"])

    assert code == 0
    summary = _summary(tmp_path)
    assert list(summary["tiers"]) == ["capability"]


def test_an_unknown_tier_is_a_config_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code = main(
        ["evals", "run", "--tier", "flaky", "--results", str(tmp_path)],
        client=AppClient(_config(), transport=FakeApp().transport),
        sim=_scripted_sim(_config(), []),
    )

    assert code == 2
    assert "tier 'flaky'" in capsys.readouterr().err


def _drift_run(tmp_path: Path, queue: list[str | int | None]) -> dict[str, Any]:
    fake = FakeApp()
    fake.app_version = "1.0+gaaa111"
    # Reads in order: the pin, then one before each interview.
    fake.version_queue = queue
    _run_chat(
        tmp_path,
        fake,
        ["--n", "2", "--workers", "1"],
        ["hello", "DONE", "hello", "DONE"],
        trials=2,
    )
    return _summary(tmp_path)


def test_a_changed_app_commit_ends_the_batch_as_infra(tmp_path: Path) -> None:
    summary = _drift_run(tmp_path, ["1.0+gaaa111", "1.0+gaaa111", "1.0+gbbb222"])

    assert sorted(summary["interviews"].values()) == ["complete", "infra"]
    [cut] = [r for r in summary["rows"] if r["status"] == "infra"]
    assert cut["error"] == "app commit changed"
    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["commit_drift"] == {"pinned": "aaa111", "seen": "bbb222"}
    assert (
        "commit drift: aaa111 -> bbb222" in (tmp_path / "pin" / "digest.md").read_text()
    )


def test_an_unchanged_app_commit_runs_every_interview(tmp_path: Path) -> None:
    summary = _drift_run(tmp_path, [])

    assert sorted(summary["interviews"].values()) == ["complete", "complete"]
    manifest = json.loads((tmp_path / "pin" / "manifest.json").read_text())
    assert manifest["commit_drift"] is None
    assert "commit drift" not in (tmp_path / "pin" / "digest.md").read_text()


def test_a_failed_version_read_leaves_the_batch_running(tmp_path: Path) -> None:
    summary = _drift_run(tmp_path, ["1.0+gaaa111", 500])

    assert sorted(summary["interviews"].values()) == ["complete", "complete"]
