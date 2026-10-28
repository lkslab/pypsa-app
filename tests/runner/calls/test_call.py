"""Call validation and `collect` over a scripted executor."""

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from pydantic import ValidationError

from runner.calls.call import Call, ExecResult, collect


def _call(output_cap: int = 1024) -> Call:
    return Call(argv=["x"], cwd=Path("/w"), timeout=5, output_cap=output_cap)


def _result(**fields: object) -> ExecResult:
    base = {
        "stdout": "",
        "stderr": "",
        "exit_code": 0,
        "truncated": False,
        "timed_out": False,
    }
    return ExecResult.model_validate(base | fields)


class _Scripted:
    pixi = "pixi"

    def __init__(self, *items: str | ExecResult) -> None:
        self._items = items

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        for item in self._items:
            yield item


def test_call_is_frozen() -> None:
    with pytest.raises(ValidationError):
        _call().timeout = 9


def test_call_refuses_extra_fields() -> None:
    with pytest.raises(ValidationError):
        Call.model_validate(
            {"argv": [], "cwd": "/w", "timeout": 1, "output_cap": 1, "stage": {}}
        )


def test_call_parses_cwd_from_a_json_string() -> None:
    call = Call.model_validate_json(_call().model_dump_json())

    assert call.cwd == Path("/w")
    assert call.stdin is None
    assert call.job == "tool"


async def test_collect_joins_lines_and_keeps_stderr_and_exit_code() -> None:
    executor = _Scripted("a", "b", _result(stderr="err", exit_code=3))

    result = await collect(executor, _call())

    assert result.stdout == "a\nb\n"
    assert result.stderr == "err"
    assert result.exit_code == 3
    assert not result.truncated


async def test_collect_without_lines_has_empty_stdout() -> None:
    result = await collect(_Scripted(_result()), _call())

    assert result.stdout == ""


async def test_collect_caps_stdout_and_sets_truncated() -> None:
    executor = _Scripted("a" * 10, "b" * 10, _result())

    result = await collect(executor, _call(output_cap=15))

    assert result.stdout == "a" * 10 + "\n" + "b" * 4
    assert len(result.stdout.encode()) == 15
    assert result.truncated


async def test_collect_passes_the_result_flags_through() -> None:
    executor = _Scripted(
        "x", _result(truncated=True, timed_out=True, line_truncated=True, exit_code=-1)
    )

    result = await collect(executor, _call())

    assert result.truncated
    assert result.timed_out
    assert result.line_truncated
    assert result.exit_code == -1


async def test_collect_raises_on_a_stream_without_a_result() -> None:
    with pytest.raises(RuntimeError, match="ended without a result"):
        await collect(_Scripted("a"), _call())


async def test_collect_stops_retaining_lines_past_the_cap_and_drains_to_the_result() -> (
    None
):
    drained: list[str] = []

    class _Many:
        pixi = "pixi"

        async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
            for i in range(100_000):
                drained.append("x")
                yield "y" * 100
            yield _result(exit_code=7)

    result = await collect(_Many(), _call(output_cap=1000))

    assert len(drained) == 100_000
    assert result.exit_code == 7
    assert result.truncated
    assert len(result.stdout.encode()) == 1000


async def test_collect_never_exceeds_the_cap_on_a_split_multibyte_character() -> None:
    executor = _Scripted("a" * 4, "é" * 4, _result())

    result = await collect(executor, _call(output_cap=6))

    assert result.stdout == "aaaa\n"
    assert result.truncated


async def test_collect_output_exactly_at_the_cap_is_not_truncated() -> None:
    result = await collect(_Scripted("aaa", _result()), _call(output_cap=4))

    assert result.stdout == "aaa\n"
    assert not result.truncated


async def test_collect_a_line_filling_the_cap_then_another_is_truncated() -> None:
    result = await collect(_Scripted("aaa", "b", _result()), _call(output_cap=4))

    assert result.stdout == "aaa\n"
    assert result.truncated


async def test_collect_only_the_trailing_newline_crossing_the_cap_is_truncated() -> (
    None
):
    result = await collect(_Scripted("aaaa", _result()), _call(output_cap=4))

    assert result.stdout == "aaaa"
    assert result.truncated


async def test_collect_asks_the_executor_to_drop_stdout_past_the_cap() -> None:
    seen: list[Call] = []

    class _Recording(_Scripted):
        async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
            seen.append(call)
            yield _result()

    await collect(_Recording(), _call())

    assert seen[0].drop_past_cap
