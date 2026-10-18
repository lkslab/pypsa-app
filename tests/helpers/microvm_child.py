"""A separate process that starts one microVM run and then just sits there.

`tests/runner/test_transport_microvm_kvm.py`'s runner-SIGKILL test
needs a *second* OS process holding a live `MicroVMTransport` to kill, since
killing the test process itself would also end the test. Run as:

    python -m tests.helpers.microvm_child --workdir W --image I \\
        --pixi-cache P --cache C --job-id J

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

from runner.backend import build_backend
from runner.config import RunnerConfig
from runner.models import JobCreate
from runner.pixi import PixiLayout
from runner.settings import VmSettings
from runner.vmlifecycle import VmCap


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--pixi-cache", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--job-id", required=True)
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    config = RunnerConfig(
        local_runtime="microvm",
        pixi_path=f"{args.workdir}/pixi",
        cache_dir=args.cache,
        pixi=PixiLayout.from_legacy_cache(args.pixi_cache),
        vm=VmSettings(
            image=args.image,
            run_cpus=1,
            run_memory_mib=1024,
        ),
    )
    backend = build_backend(config, VmCap(config.max_vms, 0.0))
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
