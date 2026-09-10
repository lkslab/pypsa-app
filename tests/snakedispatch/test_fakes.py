from __future__ import annotations

from tests.snakedispatch.fakes import FakeTransport


class TestFakeTransportFileRoundTrip:
    async def test_write_then_read_range_and_file_size(self):
        transport = FakeTransport()

        await transport.write_file("/work/out.txt", "0123456789")

        assert await transport.file_size("/work/out.txt") == 10
        assert await transport.read_range("/work/out.txt", 2, 3) == b"234"
        assert await transport.read_range("/work/out.txt", 100, 10) == b""
        assert await transport.file_size("/work/missing.txt") is None
        assert await transport.read_range("/work/missing.txt", 0, 10) == b""


class TestFakeTransportKillGroup:
    async def test_signal_zero_probes_liveness_without_killing(self):
        transport = FakeTransport()
        transport.alive_pids.add(1234)

        assert await transport.kill_group(1234, 0) is True
        # Still alive, a signal-0 probe never discards the pid.
        assert await transport.kill_group(1234, 0) is True
        assert transport.killed == [(1234, 0), (1234, 0)]

    async def test_signal_zero_on_dead_pid_returns_false(self):
        transport = FakeTransport()

        assert await transport.kill_group(1234, 0) is False
        assert transport.killed == [(1234, 0)]

    async def test_real_signal_terminates_then_reports_false(self):
        transport = FakeTransport()
        transport.alive_pids.add(1234)

        assert await transport.kill_group(1234, 15) is True
        assert 1234 not in transport.alive_pids
        assert await transport.kill_group(1234, 15) is False
        assert transport.killed == [(1234, 15), (1234, 15)]

    async def test_probe_then_real_kill_still_terminates(self):
        """A signal-0 probe must not desync from a later real kill."""
        transport = FakeTransport()
        transport.alive_pids.add(1234)

        assert await transport.kill_group(1234, 0) is True
        assert await transport.kill_group(1234, 15) is True
        assert await transport.kill_group(1234, 15) is False
