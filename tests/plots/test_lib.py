"""Unit tests for the pure lib.py functions the QA harness doesn't already
exercise end to end through a card subprocess."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from plots.conftest import NETWORK
from pypsa_app.plots import lib, style

if TYPE_CHECKING:
    from pathlib import Path

SCHEMA = {
    "top": {"type": int, "default": 15, "help": "show the N largest carriers"},
    "sector": {
        "type": str,
        "default": "power",
        "choices": ["power", "all"],
        "help": "power or all",
    },
}


def test_validate_params_rejects_unknown_key() -> None:
    with pytest.raises(SystemExit) as exc:
        lib.validate_params({"nope": 1}, SCHEMA, "capacity_mix")
    assert exc.value.code == 2


def test_validate_params_rejects_unknown_key_lists_legal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        lib.validate_params({"nope": 1}, SCHEMA, "capacity_mix")
    err = capsys.readouterr().err
    assert "top" in err
    assert "sector" in err


def test_validate_params_rejects_out_of_enum_value(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        lib.validate_params({"sector": "nonsense"}, SCHEMA, "capacity_mix")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "power" in err
    assert "all" in err


def test_finish_writes_triple_with_ordered_meta_and_untouched_source(
    tmp_path: Path,
) -> None:
    plt = lib.style()
    fig, ax = plt.subplots()
    ax.plot([0, 1], [0, 1])
    source: lib.Source = {"kind": "network", "path": "eur_mini.nc", "model": "eur"}

    lib.finish(
        tmp_path,
        "capacity_mix",
        {"top": 15},
        source,
        {"capacity_gw": {"solar": 1.0}},
        "a caption",
        fig,
    )

    for name in ("figure.png", "figure.html", "meta.json"):
        assert (tmp_path / name).is_file()

    raw = (tmp_path / "meta.json").read_text()
    # object_pairs_hook keeps insertion order, the property the spec pins on
    ordered = json.loads(raw, object_pairs_hook=list)
    keys = [k for k, _ in ordered]
    assert keys == ["plot_id", "params", "source", "numbers", "caption", "created"]

    meta = json.loads(raw)
    assert meta["source"] == source


def test_reference_note_none_for_self() -> None:
    n = lib.load_network(NETWORK)
    assert lib.reference_note(n, n) is None


def test_reference_note_when_snapshots_differ(
    capsys: pytest.CaptureFixture[str],
) -> None:
    n = lib.load_network(NETWORK)
    shorter = lib.load_network(NETWORK)
    shorter.set_snapshots(shorter.snapshots[:100])

    note = lib.reference_note(n, shorter)

    assert note is not None
    assert "skipped" in note
    assert note in capsys.readouterr().err


def test_draw_basemap_with_no_dir_draws_nothing_and_notes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    style.set_basemap_dir(None)
    plt = lib.style()
    _, ax = plt.subplots()

    style.draw_basemap(ax, (-8.6, 2.4, 50.0, 58.9))

    assert len(ax.lines) == 0
    assert len(ax.patches) == 0
    assert "basemap" in capsys.readouterr().err
