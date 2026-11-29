"""`testbench serve` runs the receiver, `testbench up` starts the app beside it."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Callable

import uvicorn

from testbench.api import create_app
from testbench.config import BenchConfig

Server = Callable[[BenchConfig], None]

_TERMINATE_TIMEOUT_S = 10.0


def serve(config: BenchConfig) -> None:
    """Run the receiver in the foreground; blocks until the process stops."""
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        proxy_headers=True,
        forwarded_allow_ips=config.forwarded_allow_ips,
    )


def _stop_child(child: subprocess.Popen[bytes]) -> None:
    """Terminate `child`, escalating to a kill if it outlives the grace period
    or a second `KeyboardInterrupt` lands while waiting out that period."""
    child.terminate()
    try:
        child.wait(timeout=_TERMINATE_TIMEOUT_S)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        child.kill()
        child.wait()


def up(config: BenchConfig, app_args: list[str], *, server: Server = serve) -> int:
    """Launch `config.app_command` with its OTLP endpoint pointed at testbench,
    then block in `server`; the child is never restarted if it exits early.

    On return or `KeyboardInterrupt` from `server`, the child is terminated
    (then killed after a grace period) and its return code is reported on
    stderr, returning 0. Returns 2 with a `config error: ...` line on stderr
    (consistent with `_load_config` in `testbench/cli.py`) if `config.app_command`
    can't even be launched - a mistyped `TESTBENCH_APP_COMMAND`, say.
    """
    env = os.environ.copy()
    env.update(config.instance_telemetry_env())
    try:
        child = subprocess.Popen(  # noqa: S603 - launching the configured app command by design
            [config.app_command, *app_args], env=env
        )
    except OSError as exc:
        print(f"config error: {exc}", file=sys.stderr)  # noqa: T201 - reported to the operator
        return 2
    try:
        with contextlib.suppress(KeyboardInterrupt):
            server(config)
    finally:
        _stop_child(child)

    print(f"app exited with code {child.returncode}", file=sys.stderr)  # noqa: T201 - operator-facing report
    return 0
