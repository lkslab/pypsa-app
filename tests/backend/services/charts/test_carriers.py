"""`carrier_styles`: carrier colours and nice names read from records."""

from collections.abc import Callable
from pathlib import Path

from pypsa_app.backend.schemas.charts import CarrierStyle
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.workdir.record import write_network_record
from tests.recordstats.networks import timed_network


def _record(path: Path, carriers: dict[str, tuple[str, str]]) -> Path:
    n = timed_network()
    n.add("Bus", "b0")
    for name, (color, nice_name) in carriers.items():
        n.add("Carrier", name, color=color, nice_name=nice_name)
    write_network_record(n, path)
    return path


def test_styles_carry_color_and_nice_name_of_present_carriers(tmp_path: Path) -> None:
    record = _record(tmp_path / "a", {"wind": ("#0000ff", "Wind"), "gas": ("", "Gas")})

    styles = carrier_styles([record], ["wind", "gas", "absent"])

    assert styles == {
        "wind": CarrierStyle(color="#0000ff", nice_name="Wind"),
        "gas": CarrierStyle(color=None, nice_name="Gas"),
    }


def test_first_record_wins(tmp_path: Path) -> None:
    first = _record(tmp_path / "a", {"wind": ("#111111", "First")})
    second = _record(tmp_path / "b", {"wind": ("#222222", "Second")})

    styles = carrier_styles([first, second], ["wind"])

    assert styles["wind"] == CarrierStyle(color="#111111", nice_name="First")


def test_a_later_record_supplies_carriers_the_first_lacks(tmp_path: Path) -> None:
    first = _record(tmp_path / "a", {"wind": ("#111111", "First")})
    second = _record(tmp_path / "b", {"solar": ("#222222", "Solar")})

    styles = carrier_styles([first, second], ["wind", "solar"])

    assert set(styles) == {"wind", "solar"}


def test_empty_names_give_an_empty_mapping(
    make_record: Callable[[Path], Path], tmp_path: Path
) -> None:
    assert carrier_styles([make_record(tmp_path / "r")], []) == {}


def test_a_record_without_a_carrier_table_is_skipped(tmp_path: Path) -> None:
    n = timed_network()
    n.add("Bus", "b0")
    skipped = tmp_path / "bare"
    write_network_record(n, skipped)
    styled = _record(tmp_path / "styled", {"wind": ("#0000ff", "Wind")})

    styles = carrier_styles([skipped, styled], ["wind"])

    assert styles == {"wind": CarrierStyle(color="#0000ff", nice_name="Wind")}
