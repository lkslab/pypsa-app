"""A separate process that starts one microVM run and then just sits there.

`tests/runner/vm/test_transport_kvm.py`'s runner-SIGKILL test
needs a *second* OS process holding a live `MicroVMTransport` to kill, since
killing the test process itself would also end the test. Run as:

    python -m tests.support.microvm_child --workdir W --image I \\
        --pixi-dir P --cache C --job-id J

It builds the same kind of backend the test itself would, launches one job in
it, prints ``READY <pid>`` once `create` returns (so the parent test knows the
VM exists and can read this process's own pid), then sleeps forever so
the parent can `SIGKILL` it and observe how a third backend, started fresh on
the same config, reconciles the now-orphaned VM.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from runner.backend import ShellBackend
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.exechost.settings import VmSettings
from runner.models import JobCreate
from runner.pixi import PixiLayout
from runner.vm import MicroVMTransport, VmCap, VmHost


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--pixi-dir", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--job-id", required=True)
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    config = RunnerConfig(
        local_runtime="microvm",
        pixi_path=f"{args.workdir}/pixi",
        site_tier=args.cache,
        pixi=PixiLayout.from_root(args.pixi_dir),
    )
    os.makedirs(f"{args.pixi_dir}-store", exist_ok=True)  # noqa: PTH103
    vm = VmSettings(
        image=args.image,
        pixi_dir=args.pixi_dir,
        store_dir=f"{args.pixi_dir}-store",
        run_cpus=1,
        run_memory_mib=1024,
    )
    assert config.pixi is not None
    envs = EnvStore(
        config.pixi, LocalExecutor("pixi", WorkdirLocks()), config.pixi_path
    )
    host = VmHost(vm, VmCap(1, 0.0))
    await host.start()
    backend = ShellBackend(MicroVMTransport(config, host), config, envs)
    await backend.start()
    await backend.create(args.job_id, JobCreate(workdir_path=args.workdir))

    print(f"READY {os.getpid()}", flush=True)

    # Sleeps until the parent test sends a signal (SIGKILL, in practice).
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        sys.exit(0)
