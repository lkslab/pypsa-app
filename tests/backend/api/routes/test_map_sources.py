"""The map source routes: GET .../map/sources and GET .../map/values."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.services.map.catalog import (
    network_map_sources,
)
from pypsa_app.backend.services.map.values import (
    network_source_values,
)
from tests.backend.services.map.helpers import (
    _dispatch_network,
)
from tests.support.networks import (
    RecordedNetwork,
    solved,
    write_record_network,
)

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from fastapi import APIRouter, FastAPI


# --- HTTP wiring: GET .../map/sources and GET .../map/values --------------
#
# Thin-adapter checks only: the route mounts, parses its query params, applies
# the shared `record_missing` 404 guard, and serializes exactly what the
# service already returns. The service's own behavior (catalog contents,
# value semantics) is covered in `tests/backend/services/map`, not re-verified
# here.


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


@dataclass(frozen=True)
class SourcesClient:
    client: TestClient
    record: RecordedNetwork

    def sources(self, **params: Any) -> httpx.Response:
        return self.record.get(self.client, "map/sources", **params)

    def values(self, **params: Any) -> httpx.Response:
        return self.record.get(self.client, "map/values", **params)


def _record_path_of(record: RecordedNetwork) -> Path:
    return record.record_dir


@pytest.fixture
def http_client(app: FastAPI, tmp_path: Path) -> SourcesClient:
    """One solved dispatch record, registered for HTTP calls.

    `_record_path_of` reads the same on-disk record `network_map_sources`/
    `network_source_values` can be called against directly, so a happy-path
    test can assert the HTTP body equals the service's own return value
    rather than re-deriving expectations by hand.
    """
    record = write_record_network(solved(_dispatch_network()), tmp_path)
    return SourcesClient(TestClient(app), record)


def test_an_unknown_carrier_is_a_404_through_http(http_client: SourcesClient) -> None:
    assert http_client.sources(carrier="nonesuch").status_code == 404
    assert http_client.sources(carrier="AC").status_code == 200


def test_the_sources_endpoint_returns_the_service_catalog(
    http_client: SourcesClient,
) -> None:
    expected = network_map_sources(_record_path_of(http_client.record), None)

    res = http_client.sources()

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")


def test_the_values_endpoint_returns_the_service_payload(
    http_client: SourcesClient,
) -> None:
    expected = network_source_values(
        _record_path_of(http_client.record),
        None,
        "bus",
        "a:Bus.marginal_price",
        step=None,
        start=None,
        end=None,
    )

    res = http_client.values(target="bus", source="a:Bus.marginal_price")

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")


def test_the_values_endpoint_passes_through_step_and_window(
    http_client: SourcesClient,
) -> None:
    start = pd.Timestamp("2024-01-01T00:00:00")
    end = pd.Timestamp("2024-01-01T01:00:00")
    expected = network_source_values(
        _record_path_of(http_client.record),
        None,
        "branch",
        "a:Link.p0",
        step="snapshot",
        start=start,
        end=end,
    )

    res = http_client.values(
        target="branch",
        source="a:Link.p0",
        step="snapshot",
        start=start.isoformat(),
        end=end.isoformat(),
    )

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")
    # The window actually took effect (one snapshot of two), not merely
    # accepted and ignored.
    assert expected.steps is not None
    assert expected.steps.start == [start.isoformat()]


def test_a_missing_record_is_a_404_on_sources(http_client: SourcesClient) -> None:
    shutil.rmtree(http_client.record.record_dir)

    res = http_client.sources()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_missing_record_is_a_404_on_values(http_client: SourcesClient) -> None:
    shutil.rmtree(http_client.record.record_dir)

    res = http_client.values(target="bus", source="a:Bus.p")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_an_unknown_component_is_a_404_through_http(
    http_client: SourcesClient,
) -> None:
    res = http_client.values(target="branch", source="a:Generator.p_nom")

    assert res.status_code == 404, res.text


def test_an_unknown_source_is_a_404_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(target="bus", source="s:nonesuch")

    assert res.status_code == 404, res.text


def test_a_malformed_source_is_a_422_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(target="bus", source="x:foo")

    assert res.status_code == 422, res.text


def test_a_categorical_source_is_a_422_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(target="bus", source="a:Bus.control")

    assert res.status_code == 422, res.text


def test_the_values_endpoint_accepts_a_catalog_ref(http_client: SourcesClient) -> None:
    sources = http_client.sources().json()
    statistic = sources["statistics"]["bus"][0]
    attribute = next(
        e for e in sources["attributes"]["Bus"] if e["name"] == "marginal_price"
    )

    for entry in (statistic, attribute):
        res = http_client.values(target="bus", source=entry["ref"])
        assert res.status_code == 200, res.text


def test_a_statistic_entry_has_a_label_and_no_description(
    http_client: SourcesClient,
) -> None:
    entries = http_client.sources().json()["statistics"]["bus"]

    labels = {entry["label"] for entry in entries}
    assert "Optimal Capacity" in labels
    assert all(entry["description"] is None for entry in entries)


def test_an_attribute_entry_has_a_description_and_no_label(
    http_client: SourcesClient,
) -> None:
    entries = http_client.sources().json()["attributes"]["Bus"]

    v_nom = next(entry for entry in entries if entry["name"] == "v_nom")
    assert v_nom["description"]
    assert v_nom["label"] is None
