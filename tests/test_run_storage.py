"""Unit tests for ``services/run_storage.py``, the app-side per-run console
log storage under ``settings.runs_path``.

Driven directly against a ``tmp_path`` data dir (the spec's seam), no
database and no app needed: every function here is a plain filesystem
operation keyed by a run id.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.services import run_storage

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


def _run_id() -> uuid.UUID:
    return uuid.uuid4()


def test_append_console_creates_dir_and_returns_new_size() -> None:
    run_id = _run_id()
    assert not run_storage.run_dir(run_id).exists()

    size = run_storage.append_console(run_id, "hello\n")

    assert run_storage.run_dir(run_id).is_dir()
    assert size == len(b"hello\n")
    assert run_storage.console_log_path(run_id).read_bytes() == b"hello\n"


def test_append_console_appends_and_accumulates_size() -> None:
    run_id = _run_id()
    run_storage.append_console(run_id, "hello\n")

    size = run_storage.append_console(run_id, "world\n")

    assert size == len(b"hello\nworld\n")
    assert run_storage.console_log_path(run_id).read_bytes() == b"hello\nworld\n"


def test_console_size_is_zero_when_absent() -> None:
    assert run_storage.console_size(_run_id()) == 0


def test_console_size_matches_file_size_after_append() -> None:
    run_id = _run_id()
    run_storage.append_console(run_id, "0123456789")

    assert run_storage.console_size(run_id) == 10


def test_read_console_returns_requested_slice() -> None:
    run_id = _run_id()
    run_storage.append_console(run_id, "0123456789")

    assert run_storage.read_console(run_id, offset=2, limit=3) == b"234"


def test_read_console_past_the_end_is_empty() -> None:
    run_id = _run_id()
    run_storage.append_console(run_id, "0123456789")

    assert run_storage.read_console(run_id, offset=100, limit=10) == b""


def test_read_console_is_empty_when_absent() -> None:
    assert run_storage.read_console(_run_id(), offset=0, limit=10) == b""


def test_read_console_tail_returns_the_last_lines_cut_at_a_newline() -> None:
    run_id = _run_id()
    # Each line is 10 bytes ("line-NN\n" style content, fixed width so the
    # cut point is easy to reason about independently of the implementation).
    lines = [f"line-{i:02d}\n" for i in range(20)]
    run_storage.append_console(run_id, "".join(lines))
    line_width = len(lines[0])

    # Ask for a window that lands mid-line: the tail should start cleanly at
    # the next full line rather than a truncated fragment.
    tail = run_storage.read_console_tail(run_id, max_bytes=line_width * 3 + 4)

    assert tail == "".join(lines[-3:])
    assert not tail.startswith("ne-")


def test_read_console_tail_returns_whole_file_when_it_fits() -> None:
    run_id = _run_id()
    run_storage.append_console(run_id, "solo line, no trailing newline")

    tail = run_storage.read_console_tail(run_id, max_bytes=4096)

    assert tail == "solo line, no trailing newline"


def test_read_console_tail_is_empty_when_absent() -> None:
    assert run_storage.read_console_tail(_run_id(), max_bytes=100) == ""


def test_delete_run_storage_removes_the_directory() -> None:
    run_id = _run_id()
    run_storage.append_console(run_id, "hello\n")

    run_storage.delete_run_storage(run_id)

    assert not run_storage.run_dir(run_id).exists()


def test_delete_run_storage_of_an_absent_dir_is_a_no_op() -> None:
    run_storage.delete_run_storage(_run_id())


def test_paths_sit_under_settings_runs_path() -> None:
    run_id = _run_id()

    run_dir = run_storage.run_dir(run_id)

    assert run_dir.parent == settings_module.settings.runs_path
    assert run_storage.console_log_path(run_id) == run_dir / "stdout.log"
