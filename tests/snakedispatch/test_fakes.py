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
