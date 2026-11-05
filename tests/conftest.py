"""Hooks, marker gating and env hygiene for the whole suite.

Import-light on purpose: `tests/runner`, `tests/recordstats` and
`tests/integration` collect through here without loading the app. The app world
lives in `tests/support/worlds.py`, the kvm world in `tests/support/vm.py`, and
the fixtures that touch app state import it inside their body, only once some
test module already did.
"""

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from limits.aio.storage import memory as limits_memory

from tests.support.guest_image import default_guest_image, is_path_like
from tests.support.vm import guest_image, microvm_runtime  # noqa: F401

_SETTINGS_MODULE = "pypsa_app.backend.settings"


def _app_loaded() -> bool:
    return _SETTINGS_MODULE in sys.modules


def _kvm_skip_reason() -> str | None:
    """Why a `kvm`-marked test can't run here, or None when it can."""
    from runner.vm.host import kvm_available

    if not kvm_available():
        return "KVM device /dev/kvm is missing or not accessible"
    image = default_guest_image()
    if is_path_like(image) and not Path(image).exists():
        return f"guest test image not found: {image}"
    return None


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Gate `kvm`- and `knowledge`-marked tests on what they need to run.

    `kvm` needs a usable /dev/kvm and a guest image, `knowledge` the fetched
    zygon-knowledge submodule. Both skip by default (a macOS host or a
    checkout without the private submodule has neither), and the CI job that
    owns them sets REQUIRE_KVM_TESTS=1 or REQUIRE_KNOWLEDGE_TESTS=1 so a
    missing prerequisite fails loudly there instead of silently skipping.
    """
    if item.get_closest_marker("kvm") is not None:
        _skip_or_fail(_kvm_skip_reason(), "REQUIRE_KVM_TESTS")
    if item.get_closest_marker("knowledge") is not None:
        _skip_or_fail(_knowledge_skip_reason(), "REQUIRE_KNOWLEDGE_TESTS")


def _knowledge_skip_reason() -> str | None:
    """Why a `knowledge`-marked test can't run here, or None when it can."""
    from knowledge import Knowledge
    from pypsa_app.backend.settings import KNOWLEDGE_ROOT

    if Knowledge.open(KNOWLEDGE_ROOT, "pypsa-eur") is None:
        return "the knowledge submodule is not fetched (make knowledge)"
    return None


def _skip_or_fail(reason: str | None, require_env: str) -> None:
    if reason is None:
        return
    if os.environ.get(require_env) == "1":
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(autouse=True)
def _process_state() -> Iterator[None]:
    """Isolate every test from process state (settings, singletons and the nudge).

    Also drops a developer's KNOWLEDGE_DIR: unit tests read the bundled tree
    unless passed `knowledge_dir`. Takes no fixtures and must be set up before
    `monkeypatch`. A no-op until a test module imported the app.
    """
    if not _app_loaded():
        yield
        return
    import pypsa_app.backend.settings as settings_module
    from pypsa_app.backend import jobs_nudge, process_state
    from pypsa_app.backend.jobs_nudge import MemoryJobNudge

    instance = settings_module.current()
    settings_module.install_overrides(knowledge_dir=None)
    yield
    settings_module.install(instance)
    process_state.reset()
    jobs_nudge.install(MemoryJobNudge())


@pytest.fixture(autouse=True)
def _frozen_ratelimit_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the clock `limits`' MemoryStorage counts windows by mid-minute,
    mid-hour and mid-day, so a test's burst of requests never straddles a
    window boundary, where the sliding counter's weighting of the previous
    window lets the N+1th request through."""
    monkeypatch.setattr(
        limits_memory, "time", SimpleNamespace(time=lambda: 1_800_000_030.0)
    )


@pytest.fixture(autouse=True)
def _no_otel_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer shell with an OTLP endpoint set must not turn assistant
    trace export on inside the suite. The tracing tests inject their own
    exporter through ``telemetry.configure(exporter=...)`` instead."""
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)


@pytest.fixture(autouse=True, scope="session")
def _no_developer_dotenv() -> Iterator[None]:
    """Settings() built inside tests must not read a developer .env.

    The env_file is disabled on the class, so every construction resolves
    from explicit kwargs and the env vars a test sets, nothing else.
    """
    if not _app_loaded():
        yield
        return
    import pypsa_app.backend.settings as settings_module

    previous = settings_module.Settings.model_config.get("env_file")
    settings_module.Settings.model_config["env_file"] = None
    yield
    settings_module.Settings.model_config["env_file"] = previous


@pytest.fixture(autouse=True)
def _keep_caplog_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep caplog working: `create_app` reconfigures logging with `force=True`."""
    if not _app_loaded():
        return
    monkeypatch.setattr(
        "pypsa_app.backend.observability.bootstrap.configure_logging", lambda *_: None
    )
