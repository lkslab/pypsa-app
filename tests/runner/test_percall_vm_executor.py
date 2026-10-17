"""Behavioral tests for MicroVMExecutor, run against a real libkrun VM.

Mirrors `tests/runner/test_percall_executor.py`'s coverage of `LocalExecutor` so the
two share the same `Executor` seam guarantees, plus the microVM-specific
isolation guarantees (workdir visibility, the hidden app dir, no network, no
inherited env or fds) and, for the `dryrun` job class, the shared image's own
guarantees (PUBLIC network, the workdir still visible, `pixi` on PATH, no
`/opt/tools`); the `tool` job class instead gets no network and the image's
baked `/opt/tools` pixi env ahead of PATH. Every test is `kvm`-marked and
skips on a host without a usable `/dev/kvm` and a guest image (see
`tests/conftest.py`'s `pytest_runtest_setup`). The dedicated KVM CI job is
where these run for real. None of this module's own imports touch
`microsandbox`, so it collects fine even without the `microvm` extra
installed. Only the `microvm_runtime` fixture (defined in conftest.py)
imports `runner.percall.vm` lazily, and only once a `kvm`-marked test actually
runs.
"""

import asyncio
import os
import time
from pathlib import Path

import pytest

from runner.control import APP_DIR
from runner.percall.admission import VmAdmission
from runner.percall.executor import (
    ExecResult,
    VmBusyError,
    WriteRefusedError,
    stage_path,
)
from runner.percall.policy import MountPolicy
from tests.helpers.vm_env import NO_NESTED_EGRESS
from tests.helpers.waiting import async_wait_for

pytestmark = [
    pytest.mark.kvm,
    # Shares the session-scoped `microvm_runtime` fixture's event loop
    # (`loop_scope="session"` on that fixture in conftest.py); otherwise
    # pytest-asyncio's default function-scoped loop would tear down between
    # tests while the fixture's VMs and admission locks are still live.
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
    """MIRROR host permissions. A guest write lands with the same mode a host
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


async def test_tool_job_has_the_baked_tool_stack_with_no_network(
    microvm_runtime, tmp_path: Path
) -> None:
    """The tool job's `tool_env` puts /opt/tools ahead of the base guest
    PATH, so its baked pixi env's own python resolves under it and imports
    the scientific stack; the job still has no network (`test_no_network`
    and `test_tool_job_has_no_network_but_dryrun_job_does` cover that
    generally, unaffected by which python3 answers)."""
    executor = microvm_runtime.executor_for("user-a")

    which = await executor.run(
        ["/bin/sh", "-c", "command -v python3"], tmp_path, timeout=10, output_cap=1024
    )
    assert which.exit_code == 0
    assert which.stdout.strip().startswith("/opt/tools/")

    result = await executor.run(
        ["python3", "-c", "import pypsa, matplotlib"],
        tmp_path,
        timeout=30,
        output_cap=4096,
        job="tool",
    )
    assert result.exit_code == 0


async def test_dryrun_job_has_no_stray_python3_on_path(
    microvm_runtime, tmp_path: Path
) -> None:
    """The dry-run job's `guest_env` never puts /opt/tools on PATH, so
    nothing stray from the tool stack leaks into a project's own pixi.lock
    resolution."""
    executor = microvm_runtime.executor_for("user-a")

    which = await executor.run(
        ["/bin/sh", "-c", "command -v python3"],
        tmp_path,
        timeout=10,
        output_cap=1024,
        job="dryrun",
    )
    assert which.exit_code != 0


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
    if not NO_NESTED_EGRESS:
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
        VmAdmission(max_total=4, max_per_user=1, wait_seconds=0.5),
    )
    cwd_a = tmp_path / "a"
    cwd_b = tmp_path / "b"
    cwd_a.mkdir()
    cwd_b.mkdir()
    executor = microvm_runtime.executor_for("same-user")

    task_a = asyncio.create_task(
        executor.run(["/bin/sh", "-c", "sleep 3"], cwd_a, timeout=10, output_cap=1024)
    )
    await async_wait_for(
        lambda: microvm_runtime.admission.active_for("same-user") == 1 or None,
        timeout=10,
        interval=0.05,
        message="task_a never claimed the per-user slot",
    )
    try:
        with pytest.raises(VmBusyError):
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
        VmAdmission(max_total=4, max_per_user=1, wait_seconds=0.5),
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
        VmAdmission(max_total=1, max_per_user=1, wait_seconds=0.5),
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


async def test_symlink_escape_does_not_leak_onto_the_host(
    microvm_runtime, tmp_path: Path
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "ln -s /etc/passwd leak && ln -s ../sibling escape-dir"],
        cwd,
        timeout=10,
        output_cap=1024,
        job="tool",
    )
    assert result.exit_code == 0
    leak = cwd / "leak"
    escape_dir = cwd / "escape-dir"
    assert not leak.is_symlink()
    assert not escape_dir.is_symlink()
    leaked_text = leak.read_text() if leak.exists() else ""
    assert not leaked_text.startswith("root:")


async def test_dotdot_traversal_does_not_escape_the_workdir(
    microvm_runtime, tmp_path: Path
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("nope")
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "echo x > ../escape.txt; cat ../sibling/secret.txt"],
        cwd,
        timeout=10,
        output_cap=1024,
        job="tool",
    )
    assert result.exit_code != 0
    assert not (tmp_path / "escape.txt").exists()


async def test_procfs_magic_links_do_not_expose_the_host_root(
    microvm_runtime, tmp_path: Path
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    (tmp_path / "sibling").mkdir()
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        [
            "/bin/sh",
            "-c",
            f"ls /proc/1/root{tmp_path} ; readlink -f /proc/self/root",
        ],
        cwd,
        timeout=10,
        output_cap=1024,
        job="tool",
    )
    assert "sibling" not in result.stdout
    assert result.stdout.strip().splitlines()[-1] == "/"


async def test_remount_and_mount_attempts_inside_the_workdir_are_rejected(
    microvm_runtime, tmp_path: Path
) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    config = git_dir / "config"
    config.write_text("[core]\n\tbare = false\n")
    app_dir = tmp_path / APP_DIR
    app_dir.mkdir()
    (app_dir / "host-marker.txt").write_text("secret")
    executor = microvm_runtime.executor_for("user-a")

    cmd = (
        f"mount -o remount,rw .git; echo m=$?; "
        f"mount -t tmpfs none {APP_DIR}; echo t=$?; "
        f"umount {APP_DIR}; echo u=$?; "
        f"ls -A {APP_DIR}"
    )
    result = await executor.run(
        ["/bin/sh", "-c", cmd],
        tmp_path,
        timeout=10,
        output_cap=1024,
        job="tool",
    )
    codes = dict(
        line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
    )
    assert codes["m"] != "0"
    assert codes["t"] != "0"
    assert codes["u"] != "0"
    assert config.read_text() == "[core]\n\tbare = false\n"
    assert "host-marker.txt" not in result.stdout


async def test_quota_flood_is_capped_on_the_host(
    microvm_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(microvm_runtime.vm, "workdir_quota_mib", 32)
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "dd if=/dev/zero of=flood.bin bs=1M count=200"],
        tmp_path,
        timeout=30,
        output_cap=4096,
        job="tool",
    )
    assert result.exit_code != 0
    flood = tmp_path / "flood.bin"
    assert flood.stat().st_size <= 40 * 1024 * 1024


async def test_output_cap_holds_under_an_output_flood(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")
    start = time.monotonic()
    result = await executor.run(
        ["/bin/sh", "-c", "yes | head -c 50000000"],
        tmp_path,
        timeout=30,
        output_cap=4096,
        job="tool",
    )
    elapsed = time.monotonic() - start
    assert elapsed < 30
    assert result.truncated
    assert len(result.stdout.encode()) == 4096


async def test_readonly_record_path_is_mounted_and_readable_but_not_writable(
    microvm_runtime, tmp_path: Path
) -> None:
    """A network record outside the workdir (the common case: it lives under
    the app's own `data/networks`) is bound read-only at its real host path,
    readable through pyarrow like the API's own record door reads it."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    record_dir = tmp_path / "record"
    record_dir.mkdir()
    pq.write_table(pa.table({"a": [1, 2, 3]}), record_dir / "data.parquet")
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    executor = microvm_runtime.executor_for("user-a")

    read = await executor.run(
        [
            "python3",
            "-c",
            (
                "import pyarrow.parquet as pq; "
                f"print(pq.read_table('{record_dir}/data.parquet').num_rows)"
            ),
        ],
        workdir,
        timeout=10,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(record_dir)]),
    )
    assert read.exit_code == 0
    assert read.stdout.strip() == "3"

    write = await executor.run(
        ["/bin/sh", "-c", f"echo x > {record_dir}/write-attempt.txt"],
        workdir,
        timeout=10,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(record_dir)]),
    )
    assert write.exit_code != 0
    assert not (record_dir / "write-attempt.txt").exists()


async def test_promoted_record_under_app_dir_is_readable_via_nested_bind(
    microvm_runtime, tmp_path: Path
) -> None:
    """A record promoted into `<workdir>/.pypsa-app/networks/<id>` still
    surfaces despite the app-dir shadow, since the nested read-only bind
    layers on top of it. The rest of `.pypsa-app` stays empty."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    workdir = tmp_path / "workdir"
    net_dir = workdir / APP_DIR / "networks" / "net-1"
    net_dir.mkdir(parents=True)
    pq.write_table(pa.table({"a": [1]}), net_dir / "data.parquet")
    executor = microvm_runtime.executor_for("user-a")

    read = await executor.run(
        [
            "python3",
            "-c",
            (
                "import pyarrow.parquet as pq; "
                f"print(pq.read_table('{net_dir}/data.parquet').num_rows)"
            ),
        ],
        workdir,
        timeout=10,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(net_dir)]),
    )
    assert read.exit_code == 0
    assert read.stdout.strip() == "1"

    listing = await executor.run(
        ["/bin/sh", "-c", f"ls -A {APP_DIR}"],
        workdir,
        timeout=10,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(net_dir)]),
    )
    assert listing.stdout.strip() == "networks"


async def test_stream_yields_lines_then_terminal_result(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")
    items = [
        item
        async for item in executor.stream(
            ["/bin/sh", "-c", "echo a; echo b"], tmp_path, timeout=10, output_cap=1024
        )
    ]

    assert items[:-1] == ["a", "b"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out
    assert not result.truncated


async def test_stream_slow_consumer_of_fast_exited_child_is_not_timed_out(
    microvm_runtime, tmp_path: Path
) -> None:
    """Mirrors `LocalExecutor`'s same-shape regression test: a consumer
    slower than the deadline must not see a command that already exited
    reported as timed out just because the consumer's own pace ran past the
    deadline; the already-queued EXITED event (and trailing stdout) is
    drained instead."""
    executor = microvm_runtime.executor_for("user-a")
    items: list[str | ExecResult] = []
    async for item in executor.stream(
        ["/bin/sh", "-c", "echo a; echo b; echo c"],
        tmp_path,
        timeout=1,
        output_cap=1024,
    ):
        items.append(item)
        await asyncio.sleep(1.2)  # slower than the 1s deadline, on purpose

    assert items[:-1] == ["a", "b", "c"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out


async def test_stream_chatty_overrunning_command_times_out_within_bound(
    microvm_runtime, tmp_path: Path
) -> None:
    """A command that keeps emitting output faster than `_DRAIN_TIMEOUT`
    must not hold the drain open forever: it used to, since each event read
    got a fresh bound instead of one absolute cutoff for the whole drain."""
    executor = microvm_runtime.executor_for("user-a")
    start = time.monotonic()
    items: list[str | ExecResult] = [
        item
        async for item in executor.stream(
            ["/bin/sh", "-c", "while true; do echo x; sleep 0.5; done"],
            tmp_path,
            timeout=1,
            output_cap=1024,
        )
    ]
    elapsed = time.monotonic() - start

    assert elapsed < 30
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.timed_out


async def test_stream_aclose_mid_stream_returns_promptly(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")
    gen = executor.stream(
        ["/bin/sh", "-c", "echo line1; sleep 30; echo line2"],
        tmp_path,
        timeout=20,
        output_cap=1024,
    )
    first = await anext(gen)
    assert first == "line1"
    assert microvm_runtime.admission.active_for("user-a") == 1

    start = time.monotonic()
    await gen.aclose()
    elapsed = time.monotonic() - start
    assert elapsed < 15
    # aclosing forces _stream_locked's own finally to run, which destroys the
    # VM and, via the `async with ... admission.slot(...)` it unwinds
    # through, releases the admission slot too.
    assert microvm_runtime.admission.active_for("user-a") == 0


async def test_staged_file_is_visible_to_the_command_and_never_on_the_host(
    microvm_runtime, tmp_path: Path
) -> None:
    """A `stage` entry under `.pypsa-app` lands in the guest's shadow. The
    command reads it, the host never carries it - during or after the call."""
    executor = microvm_runtime.executor_for("user-a")
    rel = stage_path(".txt")

    result = await executor.run(
        ["/bin/sh", "-c", f"cat {rel} && ls {APP_DIR}"],
        tmp_path,
        timeout=10,
        output_cap=1024,
        stage={rel: "staged content"},
    )

    assert result.exit_code == 0
    assert result.stdout.startswith("staged content")
    assert not (tmp_path / APP_DIR).exists() or not list((tmp_path / APP_DIR).iterdir())


async def test_write_text_lands_on_the_host_at_the_right_path(
    microvm_runtime, tmp_path: Path
) -> None:
    executor = microvm_runtime.executor_for("user-a")

    await executor.write_text("results/notes/summary.md", "# hi\n", tmp_path)

    assert (tmp_path / "results" / "notes" / "summary.md").read_text() == "# hi\n"


async def test_write_text_into_git_fails_and_the_host_file_is_unchanged(
    microvm_runtime, tmp_path: Path
) -> None:
    """The read-only `.git` bind is the write policy, locking for the
    file-tool path the guarantee that the api's later git run never executes
    planted configuration."""
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    config = git_dir / "config"
    config.write_text("[core]\n\tbare = false\n")
    executor = microvm_runtime.executor_for("user-a")

    with pytest.raises(WriteRefusedError, match=r"\.git/config"):
        await executor.write_text(
            ".git/config", "[core]\n\tfsmonitor = evil\n", tmp_path
        )

    assert config.read_text() == "[core]\n\tbare = false\n"


async def test_write_text_into_the_app_dir_never_reaches_the_host(
    microvm_runtime, tmp_path: Path
) -> None:
    """`.pypsa-app` is the throwaway shadow. The write lands there and
    vanishes with the VM, so the app's own state file is untouched."""
    app_dir = tmp_path / APP_DIR
    app_dir.mkdir()
    project_json = app_dir / "project.json"
    project_json.write_text('{"id": "real"}')
    executor = microvm_runtime.executor_for("user-a")

    await executor.write_text(f"{APP_DIR}/project.json", '{"id": "planted"}', tmp_path)

    assert project_json.read_text() == '{"id": "real"}'


async def test_workdir_readonly_refuses_workdir_writes_but_not_snakemake_dir(
    microvm_runtime, tmp_path: Path
) -> None:
    """A live run's read-only workdir: a shell write fails and leaves the
    host unchanged, while `.snakemake/` (the dry-run lock dir) stays
    writable."""
    executor = microvm_runtime.executor_for("user-a")

    refused = await executor.run(
        ["/bin/sh", "-c", "echo x > f"],
        tmp_path,
        timeout=10,
        output_cap=1024,
        policy=MountPolicy(workdir_readonly=True),
    )
    allowed = await executor.run(
        ["/bin/sh", "-c", "echo x > .snakemake/lock"],
        tmp_path,
        timeout=10,
        output_cap=1024,
        policy=MountPolicy(workdir_readonly=True),
    )

    assert refused.exit_code != 0
    assert not (tmp_path / "f").exists()
    assert allowed.exit_code == 0
    assert (tmp_path / ".snakemake" / "lock").read_text() == "x\n"


async def test_workdir_writable_by_default(microvm_runtime, tmp_path: Path) -> None:
    executor = microvm_runtime.executor_for("user-a")

    result = await executor.run(
        ["/bin/sh", "-c", "echo x > f"], tmp_path, timeout=10, output_cap=1024
    )

    assert result.exit_code == 0
    assert (tmp_path / "f").read_text() == "x\n"
