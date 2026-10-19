"""`workdir_actions`: the project reads a turn's network tools make, over the
turn's own `Access`. Each reproduces the back-channel route it was lifted from."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.agent import workdir_actions
from tests.helpers.networks import add_network, add_record_network, stamp_record
from tests.helpers.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.policy import Access


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


def _viewer(db: Session) -> tuple[Access, Project]:
    user = add_user(db)
    project = add_project(db, user)
    return editor_access(project, user, ProjectRole.VIEWER), project


def _network_in(
    project: Project, sample_network: pypsa.Network, name: str = "raw"
) -> str:
    """A ready, app-stamped record of `project` holding `sample_network`, at
    its own unique path so two networks of the same name stay distinct."""
    rel = f"networks/{uuid.uuid4().hex[:8]}-{name}.record"
    add_record_network(project, rel, sample_network)
    stamp_record(project, rel, name=name)
    return rel


def test_list_networks_lists_only_the_turns_project(engine_db: Session) -> None:
    access, project = _viewer(engine_db)
    add_network(project, name="inside")
    owner = add_user(engine_db)
    add_network(add_project(engine_db, owner), name="outside")
    add_network(add_project(engine_db, owner), name="other-project")

    names = {n.name for n in workdir_actions.list_networks(access)}

    assert names == {"inside"}


def test_list_networks_carries_the_landing_summary(
    engine_db: Session, sample_network: pypsa.Network
) -> None:
    access, project = _viewer(engine_db)
    network = _network_in(project, sample_network)

    listed = workdir_actions.list_networks(access)

    by_name = {row.name: row.model_dump(mode="json") for row in listed}
    assert by_name["raw"]["path"] == network
    assert by_name["raw"]["solved"] is False
    assert by_name["raw"]["run_id"] is None


def test_network_statistics_answer_per_key_and_refuse_a_resample_without_time(
    engine_db: Session, sample_network: pypsa.Network
) -> None:
    access, project = _viewer(engine_db)
    network = _network_in(project, sample_network)

    response = workdir_actions.network_statistics(
        access,
        [network],
        [
            {"key": "cap", "statistic": "installed_capacity"},
            {"key": "bad", "statistic": "installed_capacity", "resample": "3h"},
        ],
    )

    results = response.model_dump(mode="json")["results"]
    assert "ok" in results["cap"]
    assert set(results["cap"]["ok"]) >= {"index", "columns", "data"}
    assert "no time axis" in results["bad"]["error"]


def test_network_statistics_of_another_projects_network_is_404(
    engine_db: Session, sample_network: pypsa.Network
) -> None:
    access, _project = _viewer(engine_db)
    other = add_project(engine_db, add_user(engine_db))
    foreign = _network_in(other, sample_network, name="theirs")

    with pytest.raises(DomainError) as refused:
        workdir_actions.network_statistics(
            access, [foreign], [{"key": "cap", "statistic": "installed_capacity"}]
        )

    assert refused.value.status_code == 404


def test_network_statistics_carry_a_profile_and_sum_groups(
    engine_db: Session, sample_network: pypsa.Network
) -> None:
    access, project = _viewer(engine_db)
    network = _network_in(project, sample_network)

    response = workdir_actions.network_statistics(
        access,
        [network],
        [
            {
                "key": "cap",
                "statistic": "installed_capacity",
                "parameters": {"groupby": "carrier"},
            },
            {
                "key": "grouped",
                "statistic": "installed_capacity",
                "parameters": {"groupby": "carrier"},
                "groups": {"Renewables": ["wind"]},
            },
            {
                "key": "needs_bus",
                "statistic": "installed_capacity",
                "parameters": {"groupby": "carrier"},
                "groups": "use_sector",
            },
        ],
    )

    results = response.model_dump(mode="json")["results"]
    cap = results["cap"]
    assert cap["ok"]["carriers"] == ["wind"]
    assert cap["profile"]["rows"] == 1
    assert cap["profile"]["top_rows"][0]["share_pct"] == 100.0
    assert cap["notes"] == []
    grouped = results["grouped"]
    assert [row[-1] for row in grouped["ok"]["index"]] == ["Renewables"]
    assert grouped["ok"]["data"] == cap["ok"]["data"]
    assert "needs parameters.bus_carrier" in results["needs_bus"]["error"]
