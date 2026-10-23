"""Filling the store: a backend's `.datasets/` folder first, else the archive."""

from __future__ import annotations

import dataclasses
import io
import zipfile
from typing import TYPE_CHECKING

import httpx
import pytest
import respx

from pypsa_app.backend.services.datasets import fetch
from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.fetch import fetch_dataset
from pypsa_app.backend.services.datasets.registry import dataset_spec
from pypsa_app.backend.services.datasets.store import dataset_state, store_root
from pypsa_app.backend.services.datasets.versions import parse_defaults
from tests.helpers.datasets import CONFIG_YAML, PIN, VERSIONS_CSV

if TYPE_CHECKING:
    from pathlib import Path

DEFAULTS = parse_defaults(PIN, VERSIONS_CSV, CONFIG_YAML)
PLANTS_URL = "https://data.pypsa.org/workflows/eur/powerplants/0.8.1/powerplants.csv"
CORINE_URL = "https://data.pypsa.org/workflows/eur/corine/v18_5/corine.zip"


@pytest.fixture(autouse=True)
def _resolvable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive's host is checked against private addresses by DNS; the
    suite resolves nothing."""
    monkeypatch.setattr(fetch, "validate_external_url", lambda url: None)


class FakeRemote:
    def __init__(self, files: dict[str, bytes] | None, name: str = "z3") -> None:
        self.name = name
        self.files = files
        self.pulled: list[tuple[str, str]] = []

    def has(self, dataset: str, version: str) -> bool:
        return self.files is not None

    def pull(self, dataset: str, version: str, dest: Path) -> None:
        self.pulled.append((dataset, version))
        for name, data in (self.files or {}).items():
            (dest / name).write_bytes(data)


def _corine_zip(*, with_tif: bool = True) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("corine/clc_legend.xls", b"legend")
        if with_tif:
            archive.writestr("corine/g250_clc06_V18_5.tif", b"TIFF-bytes")
    return buffer.getvalue()


@respx.mock
def test_a_raw_dataset_comes_from_the_archive() -> None:
    route = respx.get(PLANTS_URL).mock(
        return_value=httpx.Response(200, content=b"id,Name\n0,A\n")
    )
    manifest = fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS)
    assert route.called
    assert manifest.version == "0.8.1"
    assert manifest.origin == "archive"
    assert manifest.url == PLANTS_URL
    state = dataset_state("powerplants", "0.8.1")
    assert state.present
    assert state.files["powerplants.csv"].read_bytes() == b"id,Name\n0,A\n"
    assert not any((store_root() / ".staging").iterdir())


@respx.mock
def test_a_present_version_is_not_fetched_again() -> None:
    route = respx.get(PLANTS_URL).mock(return_value=httpx.Response(200, content=b"x"))
    fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS)
    fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS)
    assert route.call_count == 1


@respx.mock
def test_a_zip_keeps_only_the_named_member() -> None:
    respx.get(CORINE_URL).mock(return_value=httpx.Response(200, content=_corine_zip()))
    fetch_dataset("corine", remotes=[], defaults=DEFAULTS)
    state = dataset_state("corine", "v18_5")
    assert state.present
    folder = state.files["corine.tif"].parent
    assert sorted(p.name for p in folder.iterdir()) == ["corine.tif", "manifest.json"]
    assert state.files["corine.tif"].read_bytes() == b"TIFF-bytes"


@respx.mock
def test_a_zip_without_the_member_fails_and_leaves_nothing() -> None:
    respx.get(CORINE_URL).mock(
        return_value=httpx.Response(200, content=_corine_zip(with_tif=False))
    )
    with pytest.raises(DatasetError, match="holds no corine/g250"):
        fetch_dataset("corine", remotes=[], defaults=DEFAULTS)
    assert not dataset_state("corine", "v18_5").present


@respx.mock
def test_a_download_over_its_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = dataset_spec("powerplants")
    assert spec is not None
    small = dataclasses.replace(spec, byte_cap=4)
    monkeypatch.setattr(fetch, "dataset_spec", lambda name: small)
    respx.get(PLANTS_URL).mock(return_value=httpx.Response(200, content=b"0123456789"))
    with pytest.raises(DatasetError, match="cap"):
        fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS)
    assert not dataset_state("powerplants", "0.8.1").present


@respx.mock
def test_redirects_are_followed_only_to_https() -> None:
    mirror = "https://mirror.example.org/powerplants.csv"
    respx.get(PLANTS_URL).mock(
        return_value=httpx.Response(302, headers={"location": mirror})
    )
    respx.get(mirror).mock(return_value=httpx.Response(200, content=b"id\n"))
    assert (
        fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS).origin == "archive"
    )


@respx.mock
def test_a_redirect_to_plain_http_is_refused() -> None:
    respx.get(PLANTS_URL).mock(
        return_value=httpx.Response(
            302, headers={"location": "http://plain.example.org/x"}
        )
    )
    with pytest.raises(DatasetError, match="not https"):
        fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS)


@respx.mock
def test_an_archive_error_names_the_status() -> None:
    respx.get(PLANTS_URL).mock(return_value=httpx.Response(404))
    with pytest.raises(DatasetError, match="404"):
        fetch_dataset("powerplants", remotes=[], defaults=DEFAULTS)


@respx.mock
def test_a_backend_is_asked_before_the_archive() -> None:
    route = respx.get(PLANTS_URL).mock(return_value=httpx.Response(200, content=b"x"))
    remote = FakeRemote({"powerplants.csv": b"from z3\n"})
    manifest = fetch_dataset("powerplants", remotes=[remote], defaults=DEFAULTS)
    assert not route.called
    assert remote.pulled == [("powerplants", "0.8.1")]
    assert manifest.origin == "backend:z3"
    assert dataset_state("powerplants", "0.8.1").files[
        "powerplants.csv"
    ].read_bytes() == (b"from z3\n")


@respx.mock
def test_an_incomplete_backend_copy_falls_back_to_the_archive() -> None:
    respx.get(PLANTS_URL).mock(return_value=httpx.Response(200, content=b"x"))
    remote = FakeRemote({"other.csv": b"x"})
    assert fetch_dataset("powerplants", remotes=[remote], defaults=DEFAULTS).origin == (
        "archive"
    )


def test_a_synthetic_dataset_comes_only_from_a_backend() -> None:
    files = dict.fromkeys(dataset_spec("cell_capacity_factor").files, b"nc")  # type: ignore[union-attr]
    remote = FakeRemote(files)
    manifest = fetch_dataset(
        "cell_capacity_factor", remotes=[remote], defaults=DEFAULTS
    )
    assert manifest.version == "europe-2013-sarah3-era5"
    assert remote.pulled == [("cell_capacity_factor", "europe-2013-sarah3-era5")]
    with pytest.raises(DatasetError, match="precompute_cell_cf"):
        fetch_dataset(
            "cell_capacity_factor",
            "europe-2018-era5",
            remotes=[FakeRemote(None)],
            defaults=DEFAULTS,
        )


def test_an_unknown_dataset_is_refused() -> None:
    with pytest.raises(DatasetError):
        fetch_dataset("gebco", remotes=[], defaults=DEFAULTS)
