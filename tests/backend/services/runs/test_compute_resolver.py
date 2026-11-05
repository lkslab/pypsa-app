"""`compute.resolver` is the one place a backend row becomes a `ComputeBackend`."""

from __future__ import annotations

from pypsa_app.backend import process_state
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.runs import compute
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend


def _row() -> ComputeBackendRow:
    return ComputeBackendRow(name="x", type=BackendType.LOCAL, is_active=False)


def test_resolve_backend_returns_the_installed_fake_for_any_row() -> None:
    fake = install_fake_backend(FakeComputeBackend())

    assert compute.resolve_backend(_row()) is fake


def test_reset_restores_compute_backend_for() -> None:
    install_fake_backend(FakeComputeBackend())

    process_state.reset()

    assert compute.resolver.current() is compute.compute_backend_for
