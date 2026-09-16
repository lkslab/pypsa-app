"""Behavioral tests for MicroVMExecutor, run against a real libkrun sandbox.

Mirrors `tests/test_agent_executor.py`'s coverage of `LocalExecutor` so the
two share the same `Executor` seam guarantees, plus the microVM-specific
isolation guarantees (workdir visibility, the hidden app dir, no network, no
inherited env or fds) and, for the `dryrun` job class, the runner image's own
guarantees (PUBLIC network, the workdir still visible, `pixi` on PATH). Every
test is `kvm`-marked and skips on a host without a usable `/dev/kvm` and a
sandbox image (see `tests/conftest.py`'s `pytest_runtest_setup`); the
dedicated KVM CI job is where these run for real. `microvm_runtime` also
depends on its own `runner_image` fixture, so a `dryrun`-job test additionally
needs that image present. None of this module's own imports touch
`microsandbox`, so it collects fine even without the `sandbox` extra
installed -- only the `microvm_runtime` fixture (defined in conftest.py)
imports `agent.sandbox` lazily, and only once a `kvm`-marked test actually
runs.
"""

import asyncio
import os
import time
from pathlib import Path

import pytest

from agent.admission import SandboxAdmission
from agent.executor import SandboxBusyError
from snakedispatch.control import APP_DIR

pytestmark = [
    pytest.mark.kvm,
    # Shares the session-scoped `microvm_runtime` fixture's event loop
    # (`loop_scope="session"` on that fixture in conftest.py); otherwise
    # pytest-asyncio's default function-scoped loop would tear down between
    # tests while the fixture's sandboxes and admission locks are still live.
    pytest.mark.asyncio(loop_scope="session"),
]


async def test_captures_stdout_and_exit_code(microvm_runtime, tmp_path: Path) -> None:
    executor = microvm_runtime.executor_for("user-a")
    result = await executor.run(
        ["/bin/sh", "-c", "echo hi"], tmp_path, timeout=10, output_cap=1024
    )
    assert result.exit_code == 0
    assert result.stdout.strip() == "hi"
    assert not result.timed_out


async def test_stderr_captured_separately(microvm_runtime, tmp_path: Path) -> None:
    executor = microvm_runtime.executor_for("user-a")
    result = await executor.run(
        ["/bin/sh", "-c", "echo out; echo err 1>&2"],
        tmp_path,
        timeout=10,
        output_cap=1024,
    )
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"


async def test_nonzero_exit_code_reported(microvm_runtime, tmp_path: Path) -> None:
    executor = microvm_runtime.executor_for("user-a")
    result = await executor.run(
        ["/bin/sh", "-c", "exit 3"], tmp_path, timeout=10, output_cap=1024
    )
    assert result.exit_code == 3


async def test_timeout_returns_promptly(microvm_runtime, tmp_path: Path) -> None:
    executor = microvm_runtime.executor_for("user-a")
    start = time.monotonic()
    result = await executor.run(
        ["/bin/sh", "-c", "sleep 300"], tmp_path, timeout=2, output_cap=1024
    )
    elapsed = time.monotonic() - start
    assert result.timed_out
    assert result.exit_code == -1
    assert elapsed < 30


async def test_oversized_output_truncated_per_stream(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")
    cap = 100
    cmd = (
        'python3 -c "import sys; '
        "sys.stdout.write('a'*1000); sys.stderr.write('b'*1000)\""
    )
    result = await executor.run(
        ["/bin/sh", "-c", cmd], tmp_path, timeout=10, output_cap=cap
    )
    assert result.truncated
    assert len(result.stdout.encode()) == cap
    assert len(result.stderr.encode()) == cap


async def test_output_exactly_at_cap_is_not_truncated(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")
    cap = 1000
    cmd = f"python3 -c \"import sys; sys.stdout.write('a'*{cap})\""
    result = await executor.run(
        ["/bin/sh", "-c", cmd], tmp_path, timeout=10, output_cap=cap
    )
    assert not result.truncated
    assert len(result.stdout.encode()) == cap


async def test_missing_binary_is_reported_not_raised(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")
    result = await executor.run(
        ["definitely-not-a-real-binary"], tmp_path, timeout=10, output_cap=1024
    )
    assert result.exit_code != 0
    assert not result.timed_out


async def test_workdir_visible_at_real_path_with_correct_ownership(
    microvm_runtime, tmp_path: Path
) -> None:
    host_file = tmp_path / "host-created.txt"
    host_file.write_text("hi")
    executor = microvm_runtime.executor_for("user-a")

    listing = await executor.run(
        ["/bin/sh", "-c", "ls"], tmp_path, timeout=10, output_cap=1024
    )
    assert "host-created.txt" in listing.stdout

    write = await executor.run(
        ["/bin/sh", "-c", "echo from-guest > created-by-guest.txt"],
        tmp_path,
        timeout=10,
        output_cap=1024,
    )
    assert write.exit_code == 0
    created = tmp_path / "created-by-guest.txt"
    assert created.exists()
    assert created.stat().st_uid == os.getuid()


async def test_tool_job_file_write_is_mirror_permissions_on_host(
    microvm_runtime, tmp_path: Path
) -> None:
    """MIRROR host permissions: a guest write lands with the same mode a host
    process creating the file would get (0o644 for a plain redirect)."""
    executor = microvm_runtime.executor_for("user-a")

    write = await executor.run(
        ["/bin/sh", "-c", "echo hi > created-by-tool.txt"],
        tmp_path,
        timeout=10,
        output_cap=1024,
        job="tool",
    )

    assert write.exit_code == 0
    created = tmp_path / "created-by-tool.txt"
    assert oct(created.stat().st_mode)[-3:] == "644"


async def test_dryrun_job_boots_the_runner_image_and_sees_the_workdir(
    microvm_runtime, tmp_path: Path
) -> None:
    (tmp_path / "marker.txt").write_text("hi")
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["pixi", "--version"], tmp_path, timeout=60, output_cap=4096, job="dryrun"
    )
    assert result.exit_code == 0
    assert "pixi" in result.stdout.lower()

    listing = await executor.run(
        ["/bin/sh", "-c", "ls"], tmp_path, timeout=60, output_cap=4096, job="dryrun"
    )
    assert "marker.txt" in listing.stdout


async def test_tool_job_has_no_network_but_dryrun_job_does(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")

    tool_result = await executor.run(
        [
            "python3",
            "-c",
            (
                "import urllib.request; "
                "urllib.request.urlopen('https://example.org', timeout=5)"
            ),
        ],
        tmp_path,
        timeout=15,
        output_cap=4096,
        job="tool",
    )
    assert tool_result.exit_code != 0

    dryrun_result = await executor.run(
        ["curl", "-sS", "--max-time", "10", "https://example.org"],
        tmp_path,
        timeout=15,
        output_cap=4096,
        job="dryrun",
    )
    assert dryrun_result.exit_code == 0


async def test_app_dir_is_hidden_and_guest_writes_never_reach_the_host(
    microvm_runtime, tmp_path: Path
) -> None:
    app_dir = tmp_path / APP_DIR
    app_dir.mkdir()
    (app_dir / "host-marker.txt").write_text("secret")
    executor = microvm_runtime.executor_for("user-a")

    listing = await executor.run(
        ["/bin/sh", "-c", f"ls {APP_DIR}"], tmp_path, timeout=10, output_cap=1024
    )
    assert listing.stdout.strip() == ""

    write = await executor.run(
        ["/bin/sh", "-c", f"echo from-guest > {APP_DIR}/guest-write.txt"],
        tmp_path,
        timeout=10,
        output_cap=1024,
    )
    assert write.exit_code == 0
    assert not (app_dir / "guest-write.txt").exists()


async def test_git_dir_is_readable_but_never_writable_from_the_guest(
    microvm_runtime, tmp_path: Path
) -> None:
    """The api process runs git in this checkout later, so a guest-written
    hook or config key would execute on the host as the same uid."""
    git_dir = tmp_path / ".git"
    (git_dir / "hooks").mkdir(parents=True)
    config = git_dir / "config"
    config.write_text("[core]\n\tbare = false\n")
    executor = microvm_runtime.executor_for("user-a")

    read = await executor.run(
        ["/bin/sh", "-c", "cat .git/config"], tmp_path, timeout=10, output_cap=1024
    )
    assert read.exit_code == 0
    assert "bare = false" in read.stdout

    write = await executor.run(
        [
            "/bin/sh",
            "-c",
            "echo hooksPath >> .git/config; echo bad > .git/hooks/pre-commit",
        ],
        tmp_path,
        timeout=10,
        output_cap=1024,
    )
    assert write.exit_code != 0
    assert config.read_text() == "[core]\n\tbare = false\n"
    assert not (git_dir / "hooks" / "pre-commit").exists()


async def test_guest_cannot_plant_a_git_dir_before_the_clone(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "mkdir -p .git/hooks && echo bad > .git/config"],
        tmp_path,
        timeout=10,
        output_cap=1024,
    )
    assert result.exit_code != 0
    # The mount point itself may get created on the host; nothing inside it may.
    git_dir = tmp_path / ".git"
    assert not git_dir.exists() or list(git_dir.iterdir()) == []


async def test_sibling_project_directory_is_not_visible(
    microvm_runtime, tmp_path: Path
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    sibling = tmp_path / "sibling-project"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("nope")
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "ls .."], cwd, timeout=10, output_cap=1024
    )
    assert "sibling-project" not in result.stdout


async def test_no_network(microvm_runtime, tmp_path: Path) -> None:
    executor = microvm_runtime.executor_for("user-a")
    result = await executor.run(
        [
            "python3",
            "-c",
            "import socket; socket.create_connection(('1.1.1.1', 443), 3)",
        ],
        tmp_path,
        timeout=10,
        output_cap=1024,
    )
    assert result.exit_code != 0


async def test_canary_env_var_and_stray_fds_are_not_inherited(
    microvm_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOST_CANARY_VAR", "leaked")
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "env | grep -c HOST_CANARY_VAR; ls /proc/self/fd"],
        tmp_path,
        timeout=10,
        output_cap=4096,
    )
    lines = result.stdout.splitlines()
    assert lines[0] == "0"
    # 0/1/2 plus whatever fd the shell itself opened to list /proc/self/fd --
    # never a double-digit fd, which would mean something host-side leaked in.
    assert all(int(fd) < 10 for fd in lines[1:])


async def test_admission_per_user_cap_raises_busy_across_different_workdirs(
    microvm_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        microvm_runtime,
        "admission",
        SandboxAdmission(max_total=4, max_per_user=1, wait_seconds=0.5),
    )
    cwd_a = tmp_path / "a"
    cwd_b = tmp_path / "b"
    cwd_a.mkdir()
    cwd_b.mkdir()
    executor = microvm_runtime.executor_for("same-user")

    task_a = asyncio.create_task(
        executor.run(["/bin/sh", "-c", "sleep 3"], cwd_a, timeout=10, output_cap=1024)
    )
    await asyncio.sleep(0.2)  # let task_a claim the one per-user slot first
    try:
        with pytest.raises(SandboxBusyError):
            await executor.run(
                ["/bin/sh", "-c", "true"], cwd_b, timeout=10, output_cap=1024
            )
    finally:
        await task_a


async def test_admission_two_different_users_both_proceed(
    microvm_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        microvm_runtime,
        "admission",
        SandboxAdmission(max_total=4, max_per_user=1, wait_seconds=0.5),
    )
    cwd_a = tmp_path / "a"
    cwd_b = tmp_path / "b"
    cwd_a.mkdir()
    cwd_b.mkdir()

    results = await asyncio.gather(
        microvm_runtime.executor_for("user-a").run(
            ["/bin/sh", "-c", "echo a"], cwd_a, timeout=10, output_cap=1024
        ),
        microvm_runtime.executor_for("user-b").run(
            ["/bin/sh", "-c", "echo b"], cwd_b, timeout=10, output_cap=1024
        ),
    )
    assert all(r.exit_code == 0 for r in results)


async def test_same_cwd_runs_are_serialized(microvm_runtime, tmp_path: Path) -> None:
    marker = tmp_path / "marker.txt"
    marker.write_text("")
    executor = microvm_runtime.executor_for("user-a")

    script_a = f"echo A-start >> {marker.name}; sleep 0.5; echo A-end >> {marker.name}"
    script_b = script_a.replace("A-", "B-")

    await asyncio.gather(
        executor.run(
            ["/bin/sh", "-c", script_a], tmp_path, timeout=10, output_cap=1024
        ),
        executor.run(
            ["/bin/sh", "-c", script_b], tmp_path, timeout=10, output_cap=1024
        ),
    )

    lines = marker.read_text().splitlines()
    assert lines[:2] in (["A-start", "A-end"], ["B-start", "B-end"])
    assert lines[2:4] in (["A-start", "A-end"], ["B-start", "B-end"])
    assert lines[:2] != lines[2:4]


async def test_queued_same_cwd_call_holds_no_slot_while_waiting(
    microvm_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one slot in total, a second call on the same workdir must queue
    on the workdir lock and take the slot only once the first is done, not
    hold the slot while waiting (which would make it busy out instead)."""
    monkeypatch.setattr(
        microvm_runtime,
        "admission",
        SandboxAdmission(max_total=1, max_per_user=1, wait_seconds=0.5),
    )
    executor = microvm_runtime.executor_for("user-a")

    results = await asyncio.gather(
        executor.run(
            ["/bin/sh", "-c", "sleep 2; echo a"], tmp_path, timeout=10, output_cap=1024
        ),
        executor.run(
            ["/bin/sh", "-c", "echo b"], tmp_path, timeout=10, output_cap=1024
        ),
    )
    assert [r.exit_code for r in results] == [0, 0]
    assert results[0].stdout.strip() == "a"
    assert results[1].stdout.strip() == "b"
