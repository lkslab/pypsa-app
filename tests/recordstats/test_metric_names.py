"""Every metric carries PyPSA's display name."""

from __future__ import annotations

from typing import TYPE_CHECKING, get_args

import pytest

from recordstats.engine import METRICS
from recordstats.vocabulary import Metric
from tests.recordstats.networks import dispatch_network, solved

if TYPE_CHECKING:
    import pypsa


@pytest.fixture(scope="module")
def network() -> pypsa.Network:
    return solved(dispatch_network())


def test_every_metric_has_a_name() -> None:
    assert set(METRICS) == set(get_args(Metric))
    assert all(spec.name for spec in METRICS.values())


@pytest.mark.parametrize("key", sorted(set(METRICS) - {"emissions"}))
def test_name_matches_pypsa(network: pypsa.Network, key: str) -> None:
    assert getattr(network.statistics, key)().attrs["name"] == METRICS[key].name
