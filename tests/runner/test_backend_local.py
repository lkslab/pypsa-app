"""`ShellBackend` over a real `ProcessTransport`, real bash `run.sh`, fake `pixi`.

Every test runs the actual wrapper script (`build_wrapper_script`) as a real
subprocess against a temporary git checkout. Only `pixi` itself is faked
(`write_fake_pixi`), so `pixi run python -c "import ..."` and `pixi run
snakemake ...` behave exactly as the wrapper expects without needing a real
Snakemake install.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from runner import control
from runner.backend import ShellBackend
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.errors import LaunchError, WorkdirBusyError
from runner.events import JobStarted, WorkflowStarted, parse_events
from runner.models import JobCreate, JobStatusResponse
from runner.pixi import PixiLayout
from runner.plugin import LOGGER_PACKAGE, STORAGE_PACKAGE, plugin_files
from runner.runstate import REASON_NEVER_STARTED
from runner.transports.process import ProcessTransport
from runner.wrapper import REASON_LOGGER_UNAVAILABLE
from tests.support.events import job_started, workflow_started
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.runner import wait_for_exit, wait_for_state
from tests.support.waiting import async_wait_for

JOB_ID = "job-1"
STATE_TIMEOUT = 15.0
EXIT_TIMEOUT = 30.0


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


def _control_dir(workdir: Path) -> Path:
    return workdir / control.APP_DIR / control.RUNS_DIR / JOB_ID


def _backend(pixi_path: Path, **overrides: object) -> ShellBackend:
    overrides.setdefault("local_runtime", "unsafe-process")
    config = RunnerConfig(pixi_path=str(pixi_path), launch_timeout=5.0, **overrides)  # type: ignore[arg-type]
    return ShellBackend(ProcessTransport(10.0), config)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@pytest.fixture
def pixi_dir(tmp_path: Path) -> Path:
    d = tmp_path / "pixi_home"
    d.mkdir()
    return d


class TestCreate:
    async def test_writes_run_sh_plugin_and_git_json(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.2)
        backend = _backend(pixi)

        status, created = await backend.create(
            JOB_ID, JobCreate(workdir_path=str(workdir))
        )

        assert created is True
        cdir = _control_dir(workdir)
        assert (cdir / control.RUN_SCRIPT).exists()
        assert os.access(cdir / control.RUN_SCRIPT, os.X_OK)
        for package, subdir in (
            (LOGGER_PACKAGE, control.PLUGIN_DIR),
            (STORAGE_PACKAGE, control.STORAGE_PLUGIN_DIR),
        ):
            for relpath, text in plugin_files(package).items():
                assert (cdir / subdir / relpath).read_text() == text

        expected_sha = git("rev-parse", "HEAD", cwd=workdir)
        git_data = json.loads((cdir / control.GIT_FILE).read_text())
        assert git_data["sha"] == expected_sha
        assert git_data["dirty"] is False
        assert status.git_sha == expected_sha
        assert status.git_dirty is False

    async def test_run_sh_merges_sticky_args_per_key(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(
            pixi,
            default_snakemake_args=[
                "--cores",
                "all",
                "--keep-going",
                "--set-resources",
                "a:mem_mb=1",
                "b:mem_mb=1",
            ],
        )

        await backend.create(
            JOB_ID,
            JobCreate(
                workdir_path=str(workdir),
                snakemake_args=["--set-resources", "b:mem_mb=9"],
            ),
        )

        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert script.count("--set-resources") == 1
        assert "--cores all --keep-going" in script
        assert "--set-resources a:mem_mb=1 b:mem_mb=9" in script

    async def test_git_dirty_becomes_true_after_an_untracked_file(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)
        (workdir / "untracked.txt").write_text("x")

        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        assert status.git_dirty is True

    async def test_launch_probes_ignore_a_planted_fsmonitor(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)
        marker = tmp_path / "fsmonitor-fired"
        git("config", "core.fsmonitor", f"touch {marker}; false", cwd=workdir)
        (workdir / "untracked.txt").write_text("x")

        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        assert not marker.exists()
        assert status.git_sha == git("rev-parse", "HEAD", cwd=workdir).strip()
        assert status.git_dirty is True

    async def test_never_writes_to_git_exclude(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        exclude = workdir / ".git" / "info" / "exclude"
        text = exclude.read_text() if exclude.exists() else ""
        assert control.APP_DIR not in text

    async def test_second_create_is_idempotent_and_does_not_respawn(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.2)
        backend = _backend(pixi)
        spec = JobCreate(workdir_path=str(workdir))
        _, created_first = await backend.create(JOB_ID, spec)
        assert created_first is True
        run_sh = _control_dir(workdir) / control.RUN_SCRIPT
        mtime = run_sh.stat().st_mtime

        status, created_second = await backend.create(JOB_ID, spec)

        assert created_second is False
        assert run_sh.stat().st_mtime == mtime
        assert status.job_id == JOB_ID

    async def test_app_dir_configfile_is_staged_into_the_control_dir(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        source = workdir / control.APP_DIR / "sessions" / "s1" / "config.yaml"
        source.parent.mkdir(parents=True)
        source.write_text("fail: false\n")
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        await backend.create(
            JOB_ID,
            JobCreate(
                workdir_path=str(workdir),
                configfile=".pypsa-app/sessions/s1/config.yaml",
            ),
        )

        staged = _control_dir(workdir) / control.CONFIG_FILE
        assert staged.read_text() == "fail: false\n"
        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert f"--configfile {staged.relative_to(workdir)}" in script
        assert "sessions/s1" not in script

    async def test_workflow_configfile_is_passed_through(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        await backend.create(
            JOB_ID,
            JobCreate(workdir_path=str(workdir), configfile="config/config.yaml"),
        )

        assert not (_control_dir(workdir) / control.CONFIG_FILE).exists()
        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert "--configfile config/config.yaml" in script

    async def test_missing_app_dir_configfile_raises_launch_error(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        with pytest.raises(LaunchError, match="configfile not found"):
            await backend.create(
                JOB_ID,
                JobCreate(
                    workdir_path=str(workdir),
                    configfile=".pypsa-app/sessions/s1/config.yaml",
                ),
            )
        assert not (_control_dir(workdir) / control.RUN_SCRIPT).exists()

    async def test_non_git_workdir_raises_launch_error(
        self, tmp_path: Path, pixi_dir: Path
    ) -> None:
        non_git = tmp_path / "not-a-repo"
        non_git.mkdir()
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        with pytest.raises(LaunchError):
            await backend.create(JOB_ID, JobCreate(workdir_path=str(non_git)))


class TestNeverStarted:
    async def test_wrapper_that_never_starts_is_queued_then_never_started(
        self,
        workdir: Path,
        pixi_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _no_spawn(*_args: object, **_kwargs: object) -> None:
            return None

        monkeypatch.setattr(ProcessTransport, "spawn_detached", _no_spawn)
        backend = _backend(write_fake_pixi(pixi_dir))
        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        assert status.state == "queued"
        assert (await backend.status(JOB_ID, str(workdir))).state == "queued"

        run_sh = _control_dir(workdir) / control.RUN_SCRIPT
        old = run_sh.stat().st_mtime - 60.0
        os.utime(run_sh, (old, old))
        final = await backend.status(JOB_ID, str(workdir))

        assert final.state == "exited"
        assert final.exit_code is None
        assert final.reason == REASON_NEVER_STARTED


class TestStatusAndTail:
    async def test_walks_running_to_exited_with_console_lines(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, lines=["line one", "line two"], sleep=0.5)
        backend = _backend(pixi)

        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        assert status.state == "queued"
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=STATE_TIMEOUT
        )

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        assert final.exit_code == 0
        console = (_control_dir(workdir) / control.CONSOLE_LOG).read_text()
        assert "line one" in console
        assert "line two" in console

    async def test_unlock_output_is_never_truncated_by_the_main_invocation(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        """The wrapper's `--unlock` line appends to the console log, and the
        main invocation right after it must append too. Truncating there
        would corrupt the app's byte-offset tailing (an offset already past
        the unlock output, then the file shrinking out from under it)."""
        pixi = write_fake_pixi(
            pixi_dir,
            unlock_lines=["unlocking"],
            lines=["line one", "line two"],
            sleep=0.2,
        )
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        console_path = _control_dir(workdir) / control.CONSOLE_LOG
        sizes: list[int] = []

        async def sampled_exit() -> JobStatusResponse | None:
            if console_path.exists():
                sizes.append(console_path.stat().st_size)
            status = await backend.status(JOB_ID, str(workdir))
            return status if status.state == "exited" else None

        final = await async_wait_for(
            sampled_exit,
            timeout=EXIT_TIMEOUT,
            interval=0.05,
            message="job never exited",
        )
        assert final.exit_code == 0

        console = console_path.read_text()
        assert "unlocking" in console
        assert "line one" in console
        assert "line two" in console
        assert console.index("unlocking") < console.index("line one")
        # Never shrinks. A truncating main invocation would drop the file
        # back below the unlock output's size partway through.
        assert sizes == sorted(sizes)

    async def test_nonzero_exit_code_surfaces(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, exit_code=3, sleep=0.1)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        assert final.exit_code == 3

    async def test_events_are_tailable(self, workdir: Path, pixi_dir: Path) -> None:
        pixi = write_fake_pixi(
            pixi_dir,
            events=[workflow_started(), job_started(1)],
            sleep=0.1,
        )
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        tail = await backend.tail(JOB_ID, str(workdir), "events", 0, 65536)

        assert [type(e) for e in parse_events(tail.data)] == [
            WorkflowStarted,
            JobStarted,
        ]

    async def test_missing_plugin_fails_with_the_logger_reason(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(
            pixi_dir,
            has_plugin=False,
            python_stderr="pixi panicked: dist-info missing",
            sleep=0.1,
        )
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        assert final.exit_code == 1
        assert final.reason == REASON_LOGGER_UNAVAILABLE
        console = await backend.tail(JOB_ID, str(workdir), "console", 0, 65536)
        assert "pixi panicked: dist-info missing" in console.data
        events = await backend.tail(JOB_ID, str(workdir), "events", 0, 65536)
        assert events.data == ""

    async def test_run_with_the_plugin_reports_no_reason(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        assert final.exit_code == 0
        assert final.reason is None

    async def test_status_surfaces_a_reason_file_beside_a_zero_exit(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
        assert final.exit_code == 0
        (_control_dir(workdir) / control.REASON_FILE).write_text("  because\n")

        again = await backend.status(JOB_ID, str(workdir))

        assert again.reason == "because"

    async def test_tail_cuts_at_last_newline_while_running(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)
        cdir = _control_dir(workdir)
        cdir.mkdir(parents=True)
        (cdir / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        (cdir / control.HEARTBEAT_FILE).touch()
        (cdir / control.CONSOLE_LOG).write_bytes(
            b"line one\nline two\npartial no newline"
        )

        tail = await backend.tail(JOB_ID, str(workdir), "console", 0, 65536)

        assert tail.data == "line one\nline two\n"
        assert tail.exited is False
        assert tail.next_offset == len(b"line one\nline two\n")

        (cdir / control.EXIT_FILE).write_text("0")
        tail2 = await backend.tail(
            JOB_ID, str(workdir), "console", tail.next_offset, 65536
        )

        assert tail2.data == "partial no newline"
        assert tail2.exited is True

    async def test_missing_job_raises_not_found(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        from runner.errors import JobNotFoundError

        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        with pytest.raises(JobNotFoundError):
            await backend.status(JOB_ID, str(workdir))


class TestCancelAndDelete:
    async def test_cancel_on_a_sleeping_process_ends_exited_with_no_live_process(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        backend = _backend(pixi)
        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        assert status.state == "queued"
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=STATE_TIMEOUT
        )
        pid = int((_control_dir(workdir) / control.PID_FILE).read_text().strip())

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        assert result.exit_code is None
        with pytest.raises(ProcessLookupError):
            os.killpg(os.getpgid(pid), 0)

    async def test_cancel_right_after_create_leaves_no_live_process_group(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        pid_file = _control_dir(workdir) / control.PID_FILE
        # The wrapper may write its pid before or after the cancel, nothing may survive.

        def group_gone() -> bool | None:
            text = pid_file.read_text().strip() if pid_file.exists() else ""
            if not text:
                return None
            try:
                os.killpg(os.getpgid(int(text)), 0)
            except ProcessLookupError:
                return True
            return None

        await async_wait_for(
            group_gone,
            timeout=15.0,
            interval=0.05,
            message="no pid file, or its process group is still alive",
        )
        assert pid_file.exists()
        pid = int(pid_file.read_text().strip())
        with pytest.raises(ProcessLookupError):
            os.killpg(os.getpgid(pid), 0)

    async def test_cancel_is_a_no_op_once_already_exited(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.1)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"

    async def test_delete_removes_only_the_control_dir(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.1)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        await backend.delete(JOB_ID, str(workdir))

        assert not _control_dir(workdir).exists()
        assert (workdir / "Snakefile").exists()


class TestStoreToken:
    async def test_token_file_is_private_and_only_written_when_given(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.2)
        backend = _backend(pixi, cache_dir=str(workdir.parent / "cache"))

        await backend.create(
            JOB_ID,
            JobCreate(workdir_path=str(workdir), cache_token="s3cret", cache_host="h"),
        )

        token_file = _control_dir(workdir) / control.STORE_TOKEN_FILE
        assert token_file.read_text() == "s3cret"
        assert token_file.stat().st_mode & 0o777 == 0o600
        run_sh = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert "pypsa-app://h" in run_sh
        assert "s3cret" not in run_sh

    async def test_no_token_file_without_a_token(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.2)
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        assert not (_control_dir(workdir) / control.STORE_TOKEN_FILE).exists()


class TestCreateWithCache:
    async def test_cache_flags_and_env_reach_the_fake_pixi(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, sleep=0.1, argv_log=argv_log)
        cache_dir = tmp_path / "cache"
        backend = _backend(pixi, cache_dir=str(cache_dir))

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        lines = argv_log.read_text().splitlines()
        assert "--cache" in lines
        assert "--local-storage-prefix" in lines
        assert str(cache_dir / "storage" / JOB_ID) in lines
        assert lines[-1] == "SNAKEMAKE_OUTPUT_CACHE=pypsa-app://"
        assert "--storage-pypsa-app-root" in lines
        assert str(cache_dir) in lines
        assert (cache_dir / "objects").is_dir()
        assert (cache_dir / "index").is_dir()
        assert not (cache_dir / "output-cache").exists()
        # The wrapper removes its own per-job storage subdirectory once
        # snakemake exits, so the shared parent survives empty rather than
        # leaking a cancelled run's leftovers into the next one.
        assert (cache_dir / "storage").is_dir()
        assert list((cache_dir / "storage").iterdir()) == []

    async def test_no_cache_flags_or_env_when_cache_dir_unset(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, sleep=0.1, argv_log=argv_log)
        backend = _backend(pixi)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        lines = argv_log.read_text().splitlines()
        assert "--cache" not in lines
        assert lines[-1] == "SNAKEMAKE_OUTPUT_CACHE="

    async def test_cancel_removes_the_storage_prefix(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        cache_dir = tmp_path / "cache"
        backend = _backend(pixi, cache_dir=str(cache_dir))
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        storage_dir = cache_dir / "storage" / JOB_ID
        # The wrapper makes the storage dir only once the plugin probe passed.
        await async_wait_for(
            lambda: storage_dir.is_dir() or None,
            timeout=15.0,
            interval=0.05,
            message="storage dir never appeared",
        )
        assert storage_dir.is_dir()

        await backend.cancel(JOB_ID, str(workdir))

        assert not storage_dir.exists()


class TestCreateWorkdirBusyGuard:
    async def test_second_job_is_refused_while_the_first_is_running(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=30.0)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        with pytest.raises(WorkdirBusyError):
            await backend.create("job-2", JobCreate(workdir_path=str(workdir)))

        await backend.cancel(JOB_ID, str(workdir))

    async def test_proceeds_once_the_first_job_has_exited(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir, sleep=0.1)
        backend = _backend(pixi)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        status, created = await backend.create(
            "job-2", JobCreate(workdir_path=str(workdir))
        )

        assert created is True
        assert status.job_id == "job-2"


def _add_lock(workdir: Path, lock: str = "lock-a") -> None:
    (workdir / "pixi.lock").write_text(lock)
    (workdir / "pixi.toml").write_text("[project]\nname='x'\n")
    git("add", "-A", cwd=workdir)
    git("commit", "-m", "lock", cwd=workdir)


def _store_backend(pixi: Path, tmp_path: Path) -> tuple[ShellBackend, PixiLayout]:
    layout = PixiLayout.from_root(str(tmp_path / "store"))
    config = RunnerConfig(
        pixi_path=str(pixi), launch_timeout=5.0, local_runtime="unsafe-process"
    )
    store = EnvStore(layout, LocalExecutor("pixi", WorkdirLocks()), str(pixi))
    return ShellBackend(ProcessTransport(10.0), config, store), layout


class TestCreateWithEnvStore:
    async def test_run_uses_the_store_env_and_installs_once(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, argv_log=argv_log)
        backend, layout = _store_backend(pixi, tmp_path)
        _add_lock(workdir)
        second = tmp_path / "second"
        _init_git_repo(second)
        _add_lock(second)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(second)))
        await wait_for_exit(backend, JOB_ID, str(second), timeout=EXIT_TIMEOUT)

        (env_dir,) = [p for p in Path(layout.envs_dir).iterdir() if p.is_dir()]
        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert str(env_dir / "pixi.toml") in script
        assert not (workdir / ".pixi").exists()
        assert not (second / ".pixi").exists()
        log = argv_log.read_text().splitlines()
        assert log.count("install --locked") == 1
        assert f"INSTALL_PWD={env_dir}" in log
        assert f"MANIFEST={env_dir / 'pixi.toml'}" in log
        runs = [line for line in log if line.startswith("SNAKEMAKE_OUTPUT_CACHE=")]
        manifests = [line for line in log if line.startswith("MANIFEST=")]
        assert len(manifests) == len(runs) > 0
        assert set(manifests) == {f"MANIFEST={env_dir / 'pixi.toml'}"}

    async def test_an_edited_manifest_installs_a_second_env(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        pixi = write_fake_pixi(pixi_dir, argv_log=argv_log)
        backend, layout = _store_backend(pixi, tmp_path)
        _add_lock(workdir)
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        (workdir / "pixi.toml").write_text("[project]\nname='y'\n")
        await backend.create("job-2", JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, "job-2", str(workdir), timeout=EXIT_TIMEOUT)

        envs = [p for p in Path(layout.envs_dir).iterdir() if p.is_dir()]
        assert len(envs) == 2
        assert argv_log.read_text().splitlines().count("install --locked") == 2

    async def test_run_sh_names_the_store_manifest_on_every_pixi_call(
        self, workdir: Path, pixi_dir: Path, tmp_path: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend, layout = _store_backend(pixi, tmp_path)
        _add_lock(workdir)

        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert "--manifest-path" in script
        assert "--no-install" in script
        assert " install" not in script
        pixi_calls = [
            line
            for line in script.splitlines()
            if "printf" not in line
            and " run " in line
            and "--manifest-path" not in line
        ]
        assert pixi_calls == []
        assert str(layout.envs_dir) in script

    async def test_without_a_store_there_is_no_env_and_run_sh_is_unchanged(
        self, workdir: Path, pixi_dir: Path
    ) -> None:
        pixi = write_fake_pixi(pixi_dir)
        backend = _backend(pixi)

        assert await backend.ensure_env(str(workdir)) is None
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)

        script = (_control_dir(workdir) / control.RUN_SCRIPT).read_text()
        assert "--manifest-path" not in script


class TestLocalSeam:
    async def test_build_backend_uses_the_seams_env(self, tmp_path: Path) -> None:
        from runner.backend import build_backend
        from runner.calls.budget import TurnBudget
        from runner.local import LocalExec

        seam = LocalExec(env={"ONLY_VAR": "seam"}, budget=TurnBudget(1, 1, 1, 1))
        config = RunnerConfig(local_runtime="unsafe-process", launch_timeout=5.0)
        backend = build_backend(config, local=seam)

        result = await backend._transport.run('echo "${ONLY_VAR}:${HOME-unset}"')

        assert result.stdout.strip() == "seam:unset"
        assert backend._envs is seam.surface().envs
