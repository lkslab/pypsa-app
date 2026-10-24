from __future__ import annotations

from runner.models import JobCreate
from tests.runner.fakes import FakeTransport

JOB_ID = "job-1"


class TestFakeTransportFileRoundTrip:
    async def test_write_then_read_range_and_file_size(self):
        transport = FakeTransport()

        await transport.write_file("/work/out.txt", "0123456789")

        assert await transport.file_size("/work/out.txt") == 10
        assert await transport.read_range("/work/out.txt", 2, 3) == b"234"
        assert await transport.read_range("/work/out.txt", 100, 10) == b""
        assert await transport.file_size("/work/missing.txt") is None
        assert await transport.read_range("/work/missing.txt", 0, 10) == b""


class TestFakeTransportListDir:
    async def test_derives_names_from_file_keys(self):
        transport = FakeTransport()
        await transport.write_file("/work/runs/job-1/run.sh", "x")
        await transport.write_file("/work/runs/job-1/pid", "1")
        await transport.write_file("/work/runs/job-2/run.sh", "x")

        names = await transport.list_dir("/work/runs")

        assert set(names) == {"job-1", "job-2"}

    async def test_missing_directory_is_empty(self):
        transport = FakeTransport()

        assert await transport.list_dir("/work/missing") == []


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
    async def test_age_is_none_for_a_missing_path(self):
        assert await FakeTransport().age("/work/missing") is None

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
