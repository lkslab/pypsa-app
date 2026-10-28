"""Direct unit tests for `cell_driver` pieces the subprocess-driven
`test_report_cell_run.py` suite exercises only indirectly, like `_write_full`'s
short-write retry loop.
"""

from typing import Any

import pytest

from pypsa_app.backend.services.reports import cell_driver


def test_write_full_retries_short_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A signal-interrupted `os.write` can return short of the full buffer
    (PEP 475 only retries an `EINTR` that wrote nothing at all) without
    raising; `_write_full` must keep retrying with whatever remains rather
    than treat a short count as the whole line sent.
    """
    payload = b"0123456789" * 5  # 50 bytes, several short writes to land it
    written = bytearray()
    call_sizes: list[int] = []

    class _FakeOS:
        def write(self, fd: int, data: Any) -> int:
            assert fd == 99
            chunk = bytes(data)[:3]  # never more than 3 bytes per call
            written.extend(chunk)
            call_sizes.append(len(chunk))
            return len(chunk)

    monkeypatch.setattr(cell_driver, "os", _FakeOS())

    cell_driver._write_full(99, payload)

    assert bytes(written) == payload
    assert len(call_sizes) > 1
