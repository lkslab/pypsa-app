"""Each network of a statistics answer over several records names itself."""

from pathlib import Path

import pytest

from pypsa_app.backend.services.agent import network_data
from pypsa_app.backend.services.agent.network_data import agent_network_statistics
from pypsa_app.backend.services.networks.load import network_labels

RUN = "results/sessions/s/runs/1"


def test_two_scenarios_read_as_their_folders() -> None:
    # the labels the results analyst once had to guess between:
    # `solved_2040` and `networks_solved_2040`
    assert network_labels(
        [
            f"/data/p/{RUN}/shipped-pathway/networks/solved_2040.record",
            f"/data/p/{RUN}/faster-h2-dri/networks/solved_2040.record",
        ]
    ) == ["shipped-pathway", "faster-h2-dri"]


def test_two_years_of_one_scenario_read_as_their_files() -> None:
    assert network_labels(
        [
            f"{RUN}/base/networks/solved_2030.record",
            f"{RUN}/base/networks/solved_2040.record",
        ]
    ) == ["solved_2030", "solved_2040"]


def test_scenarios_and_years_at_once_keep_what_tells_them_apart() -> None:
    assert network_labels(
        [
            Path(f"{RUN}/a/networks/solved_2030.record"),
            Path(f"{RUN}/b/networks/solved_2040.record"),
        ]
    ) == ["a/networks/solved_2030", "b/networks/solved_2040"]


def test_the_same_record_twice_takes_a_suffix() -> None:
    assert network_labels(["x/n.record", "x/n.record"]) == ["n", "n_2"]


def test_the_analyst_reads_which_label_is_which_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = [
        f"{RUN}/shipped-pathway/networks/solved_2040.record",
        f"{RUN}/faster-h2-dri/networks/solved_2040.record",
    ]
    monkeypatch.setattr(
        network_data, "require_network", lambda _project, path: Path("/data/p") / path
    )
    monkeypatch.setattr(network_data, "carrier_colours", lambda *_a: {})
    frame = {
        "index": [["Link", "shipped-pathway"], ["Link", "faster-h2-dri"]],
        "columns": [["value"]],
        "data": [[164.19], [160.81]],
    }
    monkeypatch.setattr(
        network_data, "get_statistics_batch", lambda *_a: {"cost": {"ok": frame}}
    )

    answer = agent_network_statistics(
        None,  # type: ignore[arg-type]  # the project only reaches the patched lookup
        paths,
        [
            {
                "key": "cost",
                "statistic": "system_cost",
                "parameters": {"groupby": "carrier"},
            }
        ],
    )

    assert answer["cost"]["networks"] == {
        "shipped-pathway": paths[0],
        "faster-h2-dri": paths[1],
    }


def test_a_per_component_answer_says_how_to_total_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        network_data, "require_network", lambda _project, path: Path("/data/p") / path
    )
    rows = {
        "index": [["Link", f"l{i}"] for i in range(500)],
        "columns": [["value"]],
        "data": [[1.0]] * 500,
    }
    monkeypatch.setattr(
        network_data, "get_statistics_batch", lambda *_a: {"total": {"ok": rows}}
    )

    answer = agent_network_statistics(
        None,  # type: ignore[arg-type]  # the project only reaches the patched lookup
        ["a.record"],
        [
            {
                "key": "total",
                "statistic": "system_cost",
                "parameters": {"groupby": False},
            }
        ],
    )

    assert "groupby=False lists every component" in answer["total"]["error"]
    assert "networks" not in answer["total"]
