"""`FakeTransport` held to `ProcessTransport` on the file operations both serve.

Each shared case runs over a `fake` and a `process` leg, so a divergence fails
on one leg. Spawn and terminate stay process-only in
`tests/runner/test_transport_process.py`.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.models import JobCreate
from runner.transport import CommandResult
from runner.transports.process import ProcessTransport
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.transport import Transport

JOB_ID = "job-1"


@dataclass
class Leg:
    """A transport plus the leg-specific ways to stage what a case needs."""

    transport: Transport
    backdate: Callable[[str, float], None]
    expect_run: Callable[[str, CommandResult], None]


def _fake_leg() -> Leg:
    transport = FakeTransport()

    def backdate(path: str, seconds: float) -> None:
        transport.now = transport.mtimes[path] + seconds

    def expect_run(cmd: str, result: CommandResult) -> None:
        transport.responses[cmd] = result

    return Leg(transport, backdate, expect_run)


def _process_leg() -> Leg:
    def backdate(path: str, seconds: float) -> None:
        past = time.time() - seconds
        os.utime(path, (past, past))

    return Leg(ProcessTransport(10.0), backdate, lambda _cmd, _result: None)


@pytest.fixture(params=["fake", "process"])
def leg(request: pytest.FixtureRequest) -> Leg:
    return _fake_leg() if request.param == "fake" else _process_leg()


class TestRun:
    async def test_echo_returns_its_stdout_and_exit_status(self, leg: Leg):
        leg.expect_run("echo hello", CommandResult(0, "hello\n", ""))

        result = await leg.transport.run("echo hello")

        assert result == CommandResult(0, "hello\n", "")


class TestWriteFileAndReadRange:
    async def test_reads_back_the_requested_range(self, leg: Leg, tmp_path: Path):
        path = str(tmp_path / "nested" / "file.txt")
        await leg.transport.write_file(path, "0123456789")

        assert await leg.transport.read_range(path, 2, 3) == b"234"

    async def test_offset_past_eof_is_empty(self, leg: Leg, tmp_path: Path):
        path = str(tmp_path / "file.txt")
        await leg.transport.write_file(path, "hello")

        assert await leg.transport.read_range(path, 100, 10) == b""

    async def test_missing_file_is_empty(self, leg: Leg, tmp_path: Path):
        assert await leg.transport.read_range(str(tmp_path / "missing"), 0, 10) == b""


class TestFileSize:
    async def test_returns_size(self, leg: Leg, tmp_path: Path):
        path = str(tmp_path / "file.txt")
        await leg.transport.write_file(path, "12345")

        assert await leg.transport.file_size(path) == 5

    async def test_none_for_missing(self, leg: Leg, tmp_path: Path):
        assert await leg.transport.file_size(str(tmp_path / "missing")) is None


class TestListDir:
    async def test_lists_child_names(self, leg: Leg, tmp_path: Path):
        await leg.transport.write_file(str(tmp_path / "a" / "inner.txt"), "x")
        await leg.transport.write_file(str(tmp_path / "b"), "x")

        assert set(await leg.transport.list_dir(str(tmp_path))) == {"a", "b"}

    async def test_missing_directory_is_empty(self, leg: Leg, tmp_path: Path):
        assert await leg.transport.list_dir(str(tmp_path / "missing")) == []


class TestAge:
    async def test_missing_path_is_none(self, leg: Leg, tmp_path: Path):
        assert await leg.transport.age(str(tmp_path / "missing")) is None

    async def test_fresh_file_is_under_a_second(self, leg: Leg, tmp_path: Path):
        path = str(tmp_path / "heartbeat")
        await leg.transport.write_file(path, "")

        age = await leg.transport.age(path)

        assert age is not None
        assert 0 <= age < 1

    async def test_backdated_file_reports_its_age(self, leg: Leg, tmp_path: Path):
        path = str(tmp_path / "heartbeat")
        await leg.transport.write_file(path, "")
        leg.backdate(path, 120)

        age = await leg.transport.age(path)

        assert age is not None
        assert 119 < age < 125


class TestFakeRecording:
    async def test_records_each_run_cwd(self):
        transport = FakeTransport()

        await transport.run("true", cwd="/work")
        await transport.run("true")

        assert transport.run_cwds == ["/work", None]

    async def test_counts_start_and_stop(self):
        transport = FakeTransport()

        await transport.start()
        await transport.start()
        await transport.stop()

        assert (transport.start_calls, transport.stop_calls) == (2, 1)


class TestFakeLiveOnSpawn:
    @staticmethod
    async def _spawn(transport: FakeTransport) -> str:
        script = control.control_file("/work", JOB_ID, control.RUN_SCRIPT)
        await transport.spawn_detached(str(script), job_id=JOB_ID, workdir="/work")
        return str(control.control_dir("/work", JOB_ID))

    async def test_writes_pid_and_heartbeat_and_goes_live(self):
        transport = FakeTransport(live_on_spawn=True)

        run_dir = await self._spawn(transport)

        assert transport.files[f"{run_dir}/{control.PID_FILE}"] == b"4242"
        assert await transport.age(f"{run_dir}/{control.HEARTBEAT_FILE}") == 0
        assert await transport.is_alive(JOB_ID, "/work") is True

    async def test_default_only_records_the_spawn(self):
        transport = FakeTransport()

        run_dir = await self._spawn(transport)

        assert f"{run_dir}/{control.PID_FILE}" not in transport.files
        assert await transport.is_alive(JOB_ID, "/work") is False
        assert len(transport.spawned) == 1


class TestFakeTransportIsAliveAndTerminate:
    async def test_is_alive_reflects_alive_jobs(self):
        transport = FakeTransport()
        transport.alive_jobs.add(JOB_ID)

        assert await transport.is_alive(JOB_ID, "/work") is True
        assert await transport.is_alive("other-job", "/work") is False

    async def test_terminate_discards_a_live_job_and_records_the_call(self):
        transport = FakeTransport()
        transport.alive_jobs.add(JOB_ID)

        assert await transport.terminate(JOB_ID, "/work") is True
        assert JOB_ID not in transport.alive_jobs
        assert await transport.is_alive(JOB_ID, "/work") is False
        assert transport.terminated == [(JOB_ID, False)]

    async def test_terminate_records_force_flag(self):
        transport = FakeTransport()
        transport.alive_jobs.add(JOB_ID)

        await transport.terminate(JOB_ID, "/work", force=True)

        assert transport.terminated == [(JOB_ID, True)]

    async def test_terminate_is_false_for_a_job_that_was_never_alive(self):
        transport = FakeTransport()

        assert await transport.terminate(JOB_ID, "/work") is False
        assert transport.terminated == [(JOB_ID, False)]


class TestFakeTransportRelease:
    async def test_records_one_entry_per_call(self):
        transport = FakeTransport()

        await transport.release(JOB_ID, "/work")
        await transport.release(JOB_ID, "/work")

        assert transport.released == [JOB_ID, JOB_ID]


class TestFakeTransportSpawnDetached:
    async def test_records_script_job_id_and_workdir(self):
        transport = FakeTransport()

        await transport.spawn_detached("run.sh", job_id=JOB_ID, workdir="/work")

        assert transport.spawned == [("run.sh", JOB_ID, "/work", None)]

    async def test_records_max_duration(self):
        transport = FakeTransport()

        await transport.spawn_detached(
            "run.sh", job_id=JOB_ID, workdir="/work", max_duration=3600
        )

        assert transport.spawned == [("run.sh", JOB_ID, "/work", 3600)]


class TestFakeTransportClock:
    async def test_write_file_stamps_the_clock(self):
        transport = FakeTransport()
        transport.now = 100.0
        await transport.write_file("/work/f", "x")
        transport.now = 130.0

        assert transport.mtimes["/work/f"] == 100.0
        assert await transport.age("/work/f") == 30.0

    async def test_touch_creates_the_file_empty_and_restamps_it(self):
        transport = FakeTransport()
        transport.now = 5.0

        transport.touch("/work/hb")

        assert transport.files["/work/hb"] == b""
        assert await transport.age("/work/hb") == 0.0
        transport.now = 9.0
        assert await transport.age("/work/hb") == 4.0
        transport.touch("/work/hb")
        assert await transport.age("/work/hb") == 0.0

    async def test_touch_keeps_existing_content(self):
        transport = FakeTransport()
        await transport.write_file("/work/f", "abc")

        transport.touch("/work/f")

        assert transport.files["/work/f"] == b"abc"

    def test_clock_starts_at_zero(self):
        assert FakeTransport().now == 0.0


class TestFakeTransportProbeAndStage:
    async def test_probe_is_healthy_by_default(self):
        assert await FakeTransport().probe() is None

    async def test_probe_returns_the_scripted_detail(self):
        transport = FakeTransport()
        transport.probe_detail = "boom"

        assert await transport.probe() == "boom"

    async def test_stage_records_every_call(self):
        transport = FakeTransport()
        spec = JobCreate(workdir_path="/work")

        await transport.stage(JOB_ID, "/work", spec)

        assert transport.staged == [(JOB_ID, "/work", spec)]
