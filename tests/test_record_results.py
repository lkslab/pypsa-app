"""A record's outputs come back onto the network `build_network` returns.

datarecord's own `build` reconstructs the model inputs alone. The app reads
`n.statistics` off the built network (the statistics route, the agent's
`network_statistics` tool, reports), so the dispatch and the optimised
capacities a record stores have to be on it, or every results-based
statistic is a table of missing values with the right snapshots.
"""

from pathlib import Path

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.record import build_network, write_network_record
from tests.helpers.networks import dispatch_network, solved


@pytest.fixture(scope="module")
def solved_network() -> pypsa.Network:
    return solved(dispatch_network())


@pytest.fixture
def rebuilt(solved_network: pypsa.Network, tmp_path: Path) -> pypsa.Network:
    record = tmp_path / "solved"
    write_network_record(solved_network, record)
    return build_network(record)


def test_dispatch_series_come_back(
    solved_network: pypsa.Network, rebuilt: pypsa.Network
) -> None:
    pd.testing.assert_frame_equal(
        rebuilt.generators_t.p,
        solved_network.generators_t.p,
        check_index_type=False,
        check_freq=False,
    )
    pd.testing.assert_frame_equal(
        rebuilt.links_t.p0,
        solved_network.links_t.p0,
        check_index_type=False,
        check_freq=False,
    )
    pd.testing.assert_frame_equal(
        rebuilt.buses_t.marginal_price,
        solved_network.buses_t.marginal_price,
        check_index_type=False,
        check_freq=False,
    )


def test_optimised_capacities_come_back(
    solved_network: pypsa.Network, rebuilt: pypsa.Network
) -> None:
    pd.testing.assert_series_equal(
        rebuilt.generators.p_nom_opt, solved_network.generators.p_nom_opt
    )
    pd.testing.assert_series_equal(
        rebuilt.links.p_nom_opt, solved_network.links.p_nom_opt
    )


def test_static_string_outputs_come_back(
    solved_network: pypsa.Network, rebuilt: pypsa.Network
) -> None:
    # `control` is `Slack` on one bus per sub-network, `PQ` (the default) elsewhere.
    pd.testing.assert_series_equal(rebuilt.buses.control, solved_network.buses.control)


def test_statistics_read_the_dispatch(
    solved_network: pypsa.Network, rebuilt: pypsa.Network
) -> None:
    expected = solved_network.statistics.supply(groupby="carrier")
    got = rebuilt.statistics.supply(groupby="carrier")

    pd.testing.assert_series_equal(got, expected, check_names=False)
    assert got.notna().all()
    assert got.sum() > 0


def test_an_unsolved_record_builds_with_empty_outputs(tmp_path: Path) -> None:
    record = tmp_path / "unsolved"
    write_network_record(dispatch_network(), record)

    n = build_network(record)

    assert n.generators_t.p.empty
    assert (n.generators.p_nom_opt == 0).all()
