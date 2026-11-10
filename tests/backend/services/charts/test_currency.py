"""Lettering `currency` in a chart's unit from the records' stamps."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.charts import ChartPayload
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.workdir.record import convert_to_record
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("comparison")


def _stamped(
    store: FixtureStore, tmp_path: Path, codes: list[str | None]
) -> list[Path]:
    """Records of the comparison fixture's networks, stamped with `codes`."""
    members = store.get("comparison").members[: len(codes)]
    records: list[Path] = []
    for i, (member, code) in enumerate(zip(members, codes, strict=True)):
        source = tmp_path / f"{i}.nc"
        member.network.export_to_netcdf(source)
        dest = tmp_path / f"{i}.record"
        convert_to_record(
            source,
            dest,
            staging_root=tmp_path / "staging",
            origin="converted",
            source_path=None,
            run_id=None,
            display_name=source.name,
            replace=True,
            currency=code,
        )
        records.append(dest)
    return records


def _unit(store: FixtureStore, tmp_path: Path, codes: list[str | None]) -> str | None:
    records = _stamped(store, tmp_path, codes)
    networks = store.get("comparison").networks
    query = {"metric": "capex", "groupby": ["carrier"]}
    return render_payload("statistics", query, records, networks[: len(records)]).unit


def test_records_that_agree_letter_the_unit(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    assert _unit(stats_fixtures, tmp_path, ["EUR", "EUR"]) == "EUR"


def test_one_record_lettered(stats_fixtures: FixtureStore, tmp_path: Path) -> None:
    assert _unit(stats_fixtures, tmp_path, ["EUR"]) == "EUR"


@pytest.mark.parametrize("codes", [["EUR", "USD"], ["EUR", None], [None, None]])
def test_disagreeing_or_unstamped_records_keep_the_placeholder(
    stats_fixtures: FixtureStore, tmp_path: Path, codes: list[str | None]
) -> None:
    assert _unit(stats_fixtures, tmp_path, codes) == "currency"


def test_a_record_without_a_stamp_keeps_the_placeholder(
    stats_fixtures: FixtureStore, tmp_path: Path
) -> None:
    f = stats_fixtures.get("comparison")
    assert (
        render_payload("cost_treemap", {}, f.records[:1], f.networks[:1]).unit
        == "currency"
    )


def test_notes_are_lettered_with_the_unit(
    stats_fixtures: FixtureStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (record,) = _stamped(stats_fixtures, tmp_path, ["EUR"])
    network = stats_fixtures.get("comparison").networks[:1]
    source = SOURCES["cost_treemap"]
    payload = ChartPayload.model_construct(
        data=None,
        unit="currency",
        notes=["net system cost -1 bn currency", "currency_x stays"],
        carriers={},
    )
    monkeypatch.setattr(source, "render", lambda *_a, **_k: payload)
    out = render_payload("cost_treemap", {}, [record], network)
    assert out.unit == "EUR"
    assert out.notes == ["net system cost -1 bn EUR", "currency_x stays"]


def test_notes_keep_the_placeholder_without_a_code(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = stats_fixtures.get("comparison")
    source = SOURCES["cost_treemap"]
    payload = ChartPayload.model_construct(
        data=None, unit=None, notes=["1 bn currency"], carriers={}
    )
    monkeypatch.setattr(source, "render", lambda *_a, **_k: payload)
    out = render_payload("cost_treemap", {}, f.records[:1], f.networks[:1])
    assert out.unit is None
    assert out.notes == ["1 bn currency"]
