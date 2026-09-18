"""Capacity factor ranges read off a checkout's renewable profile files."""

from pathlib import Path

import numpy as np
import pytest
import xarray as xr

from pypsa_app.backend.services.agent import renewable_profiles as rp


def _write_profile(
    path: Path, buses: list[str], means: list[float], p_nom_max: list[float]
) -> None:
    """A profile like build_renewable_profiles writes: (year, bus, bin, time)
    availability with one bin, constant at each bus's mean."""
    time = np.arange(4)
    profile = np.zeros((1, len(buses), 1, len(time)))
    for i, mean in enumerate(means):
        profile[0, i, 0, :] = mean
    ds = xr.Dataset(
        {
            "profile": (("year", "bus", "bin", "time"), profile),
            "p_nom_max": (("bus", "bin"), np.array(p_nom_max)[:, None]),
        },
        coords={"year": [2013], "bus": buses, "bin": [0], "time": time},
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    ds.to_netcdf(path)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    return tmp_path / "checkout"


def test_profile_path_follows_the_run_name(workdir: Path) -> None:
    assert rp.profile_path(workdir, {}, "onwind") == (
        workdir / "resources" / "profile_onwind.nc"
    )
    assert rp.profile_path(workdir, {"run": {"name": "ref"}}, "solar") == (
        workdir / "resources" / "ref" / "profile_solar.nc"
    )
    assert rp.profile_path(workdir, {"run": {"name": ["a", "b"]}}, "solar") == (
        workdir / "resources" / "a" / "profile_solar.nc"
    )


def test_capacity_factors_are_country_means_weighted_by_installable_capacity(
    workdir: Path,
) -> None:
    _write_profile(
        workdir / "resources" / "ref" / "profile_onwind.nc",
        ["DE0 0", "DE0 1", "FR0 0"],
        [0.2, 0.4, 0.3],
        [100.0, 300.0, 200.0],
    )

    cfs = rp.capacity_factors(workdir, {"run": {"name": "ref"}}, ["onwind", "solar"])

    assert set(cfs) == {"onwind"}
    cf = cfs["onwind"]
    # DE: (0.2*100 + 0.4*300) / 400 = 0.35; FR: 0.3; all: 0.333.
    assert (cf.low_region, cf.low) == ("FR", 0.3)
    assert (cf.high_region, cf.high) == ("DE", 0.35)
    assert cf.mean == pytest.approx(0.333, abs=1e-3)


def test_offshore_ac_and_dc_pool_into_one_offwind_row(workdir: Path) -> None:
    _write_profile(
        workdir / "resources" / "profile_offwind-ac.nc", ["DE0 0"], [0.4], [10.0]
    )
    _write_profile(
        workdir / "resources" / "profile_offwind-dc.nc", ["DK0 0"], [0.5], [10.0]
    )

    cfs = rp.capacity_factors(workdir, {}, ["offwind"])

    assert cfs["offwind"].low_region == "DE"
    assert cfs["offwind"].high_region == "DK"
    assert cfs["offwind"].mean == 0.45


def test_no_file_one_country_or_no_capacity_gives_no_entry(workdir: Path) -> None:
    _write_profile(
        workdir / "resources" / "profile_onwind.nc",
        ["DE0 0", "DE0 1"],
        [0.2, 0.4],
        [1.0, 1.0],
    )
    _write_profile(
        workdir / "resources" / "profile_solar.nc",
        ["DE0 0", "FR0 0"],
        [0.1, 0.2],
        [0.0, 0.0],
    )

    cfs = rp.capacity_factors(workdir, {}, ["onwind", "solar", "solar-hsat"])

    assert cfs == {}


def test_an_unreadable_file_is_skipped(workdir: Path) -> None:
    path = workdir / "resources" / "profile_onwind.nc"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a netcdf")

    assert rp.capacity_factors(workdir, {}, ["onwind"]) == {}
