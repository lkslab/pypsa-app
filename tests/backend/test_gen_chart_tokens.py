"""The chart-token generator: letter map, EXTRAS precedence, order, drift."""

import json
import subprocess
from pathlib import Path

import pytest

from tools.gen_chart_tokens import EXTRAS, ROOT, TOKENS, build_carriers, write_tokens

PYPSA_EUR = ROOT / "workflows" / "pypsa-eur"


def _checkout(tmp_path: Path, yaml_text: str) -> Path:
    """A checkout whose `tech_colors` also hold every key EXTRAS only renames."""
    bare = "".join(
        f'    "{key}": "#123456"\n' for key, (_, raw) in EXTRAS.items() if raw is None
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "plotting.default.yaml").write_text(yaml_text + bare)
    return tmp_path


def test_matplotlib_letters_map_to_hex(tmp_path: Path) -> None:
    yaml_text = """
plotting:
  nice_names: {}
  tech_colors:
    a: b
    b: g
    c: r
    d: c
    e: m
    f: y
    g: k
    h: w
    i: "#ABCDEF"
"""
    table = build_carriers(_checkout(tmp_path, yaml_text))
    assert {k: table[k]["color"] for k in "abcdefghi"} == {
        "a": "#0000ff",
        "b": "#008000",
        "c": "#ff0000",
        "d": "#00bfbf",
        "e": "#bf00bf",
        "f": "#bfbf00",
        "g": "#000000",
        "h": "#ffffff",
        "i": "#abcdef",
    }


def test_extras_win_over_nice_names(tmp_path: Path) -> None:
    assert EXTRAS["decentral gas boiler"][0] == "Gas boiler"
    yaml_text = """
plotting:
  nice_names:
    decentral gas boiler: Something else
  tech_colors:
    decentral gas boiler: "#000001"
"""
    table = build_carriers(_checkout(tmp_path, yaml_text))
    assert table["decentral gas boiler"] == {
        "niceName": "Gas boiler",
        "color": "#db6a25",
    }


def test_output_is_sorted(tmp_path: Path) -> None:
    yaml_text = """
plotting:
  nice_names: {}
  tech_colors:
    zeta: "#000002"
    alpha: "#000003"
"""
    table = build_carriers(_checkout(tmp_path, yaml_text))
    assert list(table) == sorted(table)


def test_a_colour_that_is_not_hex_raises(tmp_path: Path) -> None:
    yaml_text = "plotting:\n  nice_names: {}\n  tech_colors:\n    a: red\n"
    with pytest.raises(ValueError, match="not a #rrggbb"):
        build_carriers(_checkout(tmp_path, yaml_text))


def test_a_missing_plotting_section_raises(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "plotting.default.yaml").write_text("other: {}\n")
    with pytest.raises(KeyError):
        build_carriers(tmp_path)


@pytest.mark.skipif(
    not (PYPSA_EUR / "config" / "plotting.default.yaml").exists(),
    reason="workflows/pypsa-eur not fetched (make deps)",
)
class TestFetchedFork:
    def test_geothermal_industry_heat_present(self) -> None:
        assert "geothermal industry heat" in build_carriers(PYPSA_EUR)

    def test_committed_tokens_match_generator(self, tmp_path: Path) -> None:
        out = tmp_path / "chart-tokens.json"
        out.write_text(TOKENS.read_text())
        write_tokens(PYPSA_EUR, out)
        assert json.loads(out.read_text()) == json.loads(TOKENS.read_text())
        commit = subprocess.run(
            ["git", "-C", str(PYPSA_EUR), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert json.loads(TOKENS.read_text())["provenance"]["commit"] == commit
