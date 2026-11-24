"""The network listing and the project-scoped access guard over the tools."""

import uuid

import pytest

from pypsa_app.backend.agent import networks_tools
from pypsa_app.backend.agent.calls import workflow_not_ready
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.models import User, UserStatus
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from tests.support.agent import run_context
from tests.support.agent_services import stub_service

BASE_RUN = uuid.UUID("0000000a-0000-0000-0000-000000000001")


async def test_list_networks_returns_paths_and_states(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = stub_service(
        monkeypatch,
        networks_tools,
        "list_project_networks",
        returns=ProjectNetworkListResponse(
            data=[
                NetworkEntry(
                    path="results/base.record",
                    state="ready",
                    name="base",
                    run_id=BASE_RUN,
                    source_path="results/base.nc",
                    version="1",
                    origin="converted",
                ),
                NetworkEntry(
                    path='weird "x"%.record',
                    state="ready",
                    name="weird",
                    origin="upload",
                ),
                NetworkEntry(
                    path="results/new.nc",
                    state="failed",
                    name="new",
                    error="not a network",
                    origin="converted",
                ),
                NetworkEntry(
                    path="results/slow.nc",
                    state="converting",
                    name="slow",
                    origin="converted",
                ),
            ]
        ),
    )

    result = await networks_tools.list_networks(run_context(deps))

    assert listing.called
    assert result == [
        {
            "path": "results/base.record",
            "state": "ready",
            "name": "base",
            "run_id": str(BASE_RUN),
            "ref": ':network{id="results/base.record"}',
        },
        {
            "path": 'weird "x"%.record',
            "state": "ready",
            "name": "weird",
            "ref": ":network{id='weird \"x\"%.record'}",
        },
        {
            "path": "results/new.nc",
            "state": "failed",
            "name": "new",
            "error": "not a network",
        },
        {"path": "results/slow.nc", "state": "converting", "name": "slow"},
    ]


async def test_list_networks_of_a_deleted_project_is_an_error(
    engine_db, deps: TurnDeps
) -> None:
    from pypsa_app.backend.models import Project

    engine_db.delete(engine_db.get(Project, deps.project_id))
    engine_db.commit()

    result = await networks_tools.list_networks(run_context(deps))

    assert result == {"error": "Project not found"}


async def test_project_scoped_calls_after_the_user_is_disabled_are_refused(
    engine_db, deps: TurnDeps
) -> None:
    user = engine_db.get(User, deps.user_id)
    user.status = UserStatus.DISABLED
    engine_db.commit()

    not_ready = await workflow_not_ready(deps)

    assert not_ready == {
        "error": "Could not read the workflow status: Your account is disabled"
    }


def test_networks_family_text_teaches_the_rename_convention() -> None:
    networks = TREE.family("networks")
    assert "`-<Type>` suffix" in networks
    assert "names never change" in networks
    assert 'pypsa.Network("' in networks


async def test_describe_network_lists_drawable_slugs_and_skip_reasons(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.catalogue import NetworkCatalogue

    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["results/base.record"],
    }
    catalogue = NetworkCatalogue.model_validate(
        {
            "profile": _profile(),
            "entries": [
                {"slug": "a", "title": "A", "role": "r", "skipped": "UNSOLVED"},
                {
                    "slug": "b",
                    "title": "B",
                    "role": "r",
                    "definition": definition,
                },
            ],
        }
    )
    require = stub_service(
        monkeypatch, networks_tools, "require_network", returns="rec"
    )
    stub_service(monkeypatch, networks_tools, "network_catalogue", returns=catalogue)
    stub_service(monkeypatch, networks_tools.boards, "board", returns=_board())

    result = await networks_tools.describe_network(
        run_context(deps), "results/base.record"
    )

    assert [(e["slug"], e.get("skipped")) for e in result["entries"]] == [
        ("a", "UNSOLVED"),
        ("b", None),
    ]
    returned = result["entries"][1]["definition"]
    assert returned["source"] == "statistics"
    assert returned["query"]["metric"] == "optimal_capacity"
    assert returned["networks"] == ["results/base.record"]
    assert require.args[1] == "results/base.record"
    assert result["profile"]["electricity"] is None


def _board(*, hidden: bool = False):
    from pypsa_app.backend.schemas.boards import Board

    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["results/base.record"],
    }
    figures = [
        {
            "entry_id": "u-1",
            "slug": None,
            "definition": definition,
            "title": "Asked",
            "gist": None,
            "origin": "asked",
        }
    ]
    if not hidden:
        figures.insert(
            0,
            {
                "entry_id": "b",
                "slug": "b",
                "definition": definition,
                "title": "B",
                "gist": None,
                "origin": "catalogue",
            },
        )
    return Board.model_validate(
        {
            "scope_kind": "network",
            "scope_id": "results/base.record",
            "name": "base",
            "version": "v",
            "figures": figures,
            "hidden": [] if not hidden else [{"slug": "b", "title": "B"}],
            "skipped": [],
        }
    )


def _profile() -> dict[str, object]:
    return {
        "solved": False,
        "stochastic": False,
        "multi_period": False,
        "periods": [],
        "horizon": None,
        "snapshot_count": 0,
        "snapshot_start": None,
        "snapshot_end": None,
        "snapshot_step": None,
        "weighted_hours": 0.0,
        "bus_count": 0,
        "countries": [],
        "components": {},
        "carriers": [],
        "storage_carriers": [],
        "generator_carriers": [],
        "bus_carriers": [],
        "atmosphere": None,
        "emission_factors": {},
        "co2_limit": None,
    }


def test_the_family_prose_names_describe_network_and_create_chart() -> None:
    networks = TREE.family("networks")

    assert "`describe_network`" in networks
    assert "`create_chart`" in networks


async def _described(deps, monkeypatch, board):
    from pypsa_app.backend.schemas.catalogue import NetworkCatalogue

    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["results/base.record"],
    }
    catalogue = NetworkCatalogue.model_validate(
        {
            "profile": _profile(),
            "entries": [
                {"slug": "a", "title": "A", "role": "r", "skipped": "UNSOLVED"},
                {"slug": "b", "title": "B", "role": "r", "definition": definition},
            ],
        }
    )
    stub_service(monkeypatch, networks_tools, "require_network", returns="rec")
    stub_service(monkeypatch, networks_tools, "network_catalogue", returns=catalogue)
    stub_service(monkeypatch, networks_tools.boards, "board", returns=board)
    return await networks_tools.describe_network(
        run_context(deps), "results/base.record"
    )


async def test_describe_network_gives_entry_ids_and_appended_figures(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _described(deps, monkeypatch, _board())

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["entry_id"] == "b"
    assert "entry_id" not in by_slug["a"]
    assert result["board"] == [{"entry_id": "u-1", "title": "Asked", "origin": "asked"}]


async def test_describe_network_shows_an_adjusted_slot_its_adjusted_definition(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    board = _board()
    adjusted = board.figures[0].model_copy(
        update={
            "origin": "adjusted",
            "definition": board.figures[0].definition.model_copy(
                update={"query": {"metric": "energy_balance"}}
            ),
        }
    )
    board.figures[0] = adjusted

    result = await _described(deps, monkeypatch, board)

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["definition"]["query"] == {"metric": "energy_balance"}
    assert by_slug["b"]["entry_id"] == "b"


async def test_describe_network_marks_hidden_entries(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = await _described(deps, monkeypatch, _board(hidden=True))

    by_slug = {e["slug"]: e for e in result["entries"]}
    assert by_slug["b"]["entry_id"] == "b"
    assert by_slug["b"]["hidden"] is True
