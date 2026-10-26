"""`resolve_pixi`: the `pixi_path` setting against PATH and pixi's own
install dir, so a dry run names the missing binary instead of an errno."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.process import pixi

if TYPE_CHECKING:
    from pathlib import Path


def test_a_path_with_a_directory_part_is_used_as_given(monkeypatch) -> None:
    monkeypatch.setattr(pixi.shutil, "which", lambda _name: None)
    assert pixi.resolve_pixi("/opt/pixi/bin/pixi") == "/opt/pixi/bin/pixi"


def test_a_bare_name_on_path_stays_bare(monkeypatch) -> None:
    monkeypatch.setattr(pixi.shutil, "which", lambda _name: "/usr/bin/pixi")
    assert pixi.resolve_pixi("pixi") == "pixi"


def test_a_bare_name_off_path_falls_back_to_the_home_install(
    monkeypatch, tmp_path: Path
) -> None:
    home_pixi = tmp_path / ".pixi" / "bin" / "pixi"
    home_pixi.parent.mkdir(parents=True)
    home_pixi.write_text("#!/bin/sh\n")
    home_pixi.chmod(0o755)
    monkeypatch.setattr(pixi.shutil, "which", lambda _name: None)
    monkeypatch.setattr(pixi, "HOME_PIXI", home_pixi)
    assert pixi.resolve_pixi("pixi") == str(home_pixi)


def test_nothing_found_names_the_path_searched(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(pixi.shutil, "which", lambda _name: None)
    monkeypatch.setattr(pixi, "HOME_PIXI", tmp_path / "absent")
    monkeypatch.setenv("PATH", "/nowhere/bin")
    with pytest.raises(pixi.PixiNotFoundError, match=r"pixi not found.*/nowhere/bin"):
        pixi.resolve_pixi("pixi")
