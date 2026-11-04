"""The process_state holders: build once, install, reset in construction order."""

import pytest

from pypsa_app.backend import database, process_state
from pypsa_app.backend.process_state import Holder


@pytest.fixture(autouse=True)
def _restore_holder_registry():
    """Holders built inside a test leave the process-wide registry afterwards."""
    saved = list(process_state._holders)
    yield
    process_state._holders[:] = saved


def test_holder_builds_once_and_returns_the_same_object():
    builds = []
    holder = Holder(lambda: builds.append(1) or object())

    assert holder.current() is holder.current()
    assert len(builds) == 1


def test_install_replaces_the_value():
    holder = Holder(object)
    first = holder.current()
    replacement = object()

    holder.install(replacement)

    assert holder.current() is replacement
    assert replacement is not first


def test_reset_calls_on_reset_once_on_a_built_value_and_rebuilds():
    seen = []
    holder = Holder(object, on_reset=seen.append)
    built = holder.current()

    holder.reset()
    holder.reset()

    assert seen == [built]
    assert holder.current() is not built


def test_reset_never_calls_on_reset_on_an_unbuilt_holder():
    seen = []
    holder = Holder(object, on_reset=seen.append)

    holder.reset()

    assert seen == []


def test_module_reset_resets_holders_in_construction_order():
    order = []
    first = Holder(lambda: "a", on_reset=lambda _: order.append("first"))
    second = Holder(lambda: "b", on_reset=lambda _: order.append("second"))
    second.current()
    first.current()

    process_state.reset()

    assert order == ["first", "second"]


def test_database_engine_is_disposed_on_reset():
    class SpyEngine:
        disposed = 0

        def dispose(self):
            self.disposed += 1

    spy = SpyEngine()
    database.engine.install(spy)  # type: ignore[arg-type]

    database.engine.reset()

    assert spy.disposed == 1
