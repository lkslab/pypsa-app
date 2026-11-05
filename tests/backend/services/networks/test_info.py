"""`record_info`: the headline facts read from a record directory."""

from collections.abc import Callable
from pathlib import Path

from pypsa_app.backend.services.networks.info import record_info


def test_record_info_reports_snapshots_carriers_and_countries(
    make_record: Callable[[Path], Path], sample_network, tmp_path: Path
) -> None:
    sample_network.buses["country"] = "DE"
    sample_network.add("Bus", "b1", carrier="AC", country="FR")
    record = make_record(tmp_path / "rec")

    info = record_info(record)

    timesteps = info["dimensions"]["timesteps"]
    assert timesteps["count"] == 3
    assert timesteps["start"].startswith("2024-01-01T00:00")
    assert timesteps["end"].startswith("2024-01-01T02:00")
    assert info["dimensions"]["periods"] == {"count": 0}
    assert info["components_count"]["Generator"] == 1
    assert info["components_count"]["Bus"] == 2
    assert not any(c.endswith("Type") for c in info["components_count"])
    assert info["facets"] is not None
    assert list(info["facets"]["carriers"]) == ["AC"]
    assert info["facets"]["countries"] == ["DE", "FR"]
