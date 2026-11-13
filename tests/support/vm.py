"""The kvm world: the guest image and a started `MicroVMRuntime`.

Imported by the root conftest, which registers both session fixtures once, so
a session boots one `VmHost`. The `runner` imports live in the fixture body:
the root conftest stays import-light.
"""

import pytest
import pytest_asyncio

from tests.support.guest_image import default_guest_image

__all__ = ["guest_image", "microvm_runtime"]


@pytest.fixture(scope="session")
def guest_image() -> str:
    """Path or reference of the one microVM guest image the `kvm` suite
    boots, for every job class (tool-call VM, dry-run, run VM alike).

    `GUEST_TEST_IMAGE` overrides it; otherwise the tarball
    `make guest-image` (or the equivalent `docker buildx build` one-liner)
    produces locally. The root `pytest_runtest_setup` already skipped every
    `kvm`-marked test before this fixture would be requested if the image is
    missing, so a test that reaches this fixture can assume it exists.
    """
    return default_guest_image()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def microvm_runtime(
    guest_image: str,
    tmp_path_factory: pytest.TempPathFactory,
):
    """A started `MicroVMRuntime`, shared by the whole `kvm` session.

    `loop_scope="session"` keeps it on the same event loop as the tests in
    `tests/runner/vm/test_executor_kvm.py` (which pins the same scope via its
    own `pytestmark`); pytest-asyncio's default function-scoped loop would
    otherwise tear down between tests while this session-scoped fixture (and
    the VMs/locks it holds) is still alive.
    """
    from runner.exechost.settings import VmSettings
    from runner.vm import MicroVMRuntime, VmCap, VmHost

    pixi_dir = tmp_path_factory.mktemp("pixi")
    vm = VmSettings(
        tool_cpus=1,
        tool_memory_mib=1024,
        image=guest_image,
        pixi_dir=str(pixi_dir),
        store_dir=str(tmp_path_factory.mktemp("store")),
        dryrun_cpus=1,
        dryrun_memory_mib=1024,
    )
    host = VmHost(vm, VmCap(4, 1.0))
    await host.start()
    yield MicroVMRuntime(host)
    await host.stop()
