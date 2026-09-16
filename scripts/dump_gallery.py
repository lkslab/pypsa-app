"""Dump the figure gallery as JSON for the headless renderer.

`gallery()` is pure (no database, no server), so the gallery can be rendered
to images without a running app: `make render-gallery` writes it here, then
`frontend/app/scripts/render-gallery.mjs` draws every variant.

    uv run python scripts/dump_gallery.py frontend/screenshots/gallery.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pypsa_app.backend.services.agent.figure_gallery import gallery


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    rows = gallery()
    args.output.write_text(json.dumps(rows, separators=(",", ":")))
    variants = sum(len(row["variants"]) for row in rows)
    print(f"{len(rows)} rows, {variants} variants -> {args.output}")  # noqa: T201 script output


if __name__ == "__main__":
    main()
