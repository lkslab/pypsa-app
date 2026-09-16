"""Build the bundled Europe outline the assistant's map figures draw under.

Reads a Natural Earth admin-0 countries GeoJSON (public domain; the 110m
file from https://github.com/nvkelso/natural-earth-vector/tree/master/geojson
is the expected input), clips every feature to a Europe bounding box, keeps
only the ISO-2 code as `properties.name` and rounds coordinates to two
decimals, then writes the FeatureCollection the figure templates embed as
`geo` under `src/pypsa_app/backend/services/agent/basemaps/europe_countries.json`.
Run once by hand and commit the output:

    uv run python scripts/build_basemap.py ~/Downloads/ne_110m_admin_0_countries.geojson
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from shapely.geometry import box, mapping, shape

OUTPUT = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "pypsa_app"
    / "backend"
    / "services"
    / "agent"
    / "basemaps"
    / "europe_countries.json"
)

# Lon/lat box: the Atlantic edge of Ireland and Portugal to the Urals, the
# Mediterranean coast of Africa to the north cape.
EUROPE = box(-25.0, 33.0, 45.0, 72.0)
DECIMALS = 2


def _iso2(props: dict[str, Any]) -> str | None:
    for key in ("ISO_A2_EH", "ISO_A2", "WB_A2"):
        value = props.get(key)
        if isinstance(value, str) and len(value) == 2 and value != "-9":  # noqa: PLR2004
            return value.upper()
    return None


def _round(coords: Any) -> Any:
    if isinstance(coords, (int, float)):
        return round(coords, DECIMALS)
    return [_round(c) for c in coords]


def build(source: Path) -> dict[str, Any]:
    raw = json.loads(source.read_text())
    features: list[dict[str, Any]] = []
    for feature in raw["features"]:
        name = _iso2(feature.get("properties") or {})
        if name is None:
            continue
        geometry = shape(feature["geometry"])
        clipped = geometry.intersection(EUROPE)
        if clipped.is_empty:
            continue
        clipped = clipped.simplify(0.02, preserve_topology=True)
        if clipped.is_empty or clipped.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        geo = mapping(clipped)
        features.append(
            {
                "type": "Feature",
                "properties": {"name": name},
                "geometry": {
                    "type": geo["type"],
                    "coordinates": _round(geo["coordinates"]),
                },
            }
        )
    features.sort(key=lambda f: f["properties"]["name"])
    return {"type": "FeatureCollection", "features": features}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Natural Earth admin-0 GeoJSON")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    collection = build(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(collection, separators=(",", ":")) + "\n")
    print(  # noqa: T201 script output
        f"{len(collection['features'])} countries, "
        f"{args.output.stat().st_size // 1024} KB -> {args.output}"
    )


if __name__ == "__main__":
    main()
