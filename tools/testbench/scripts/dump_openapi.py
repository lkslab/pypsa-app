"""Write the OpenAPI schema to `openapi.json` for the frontend's typegen.

`create_app(BenchConfig())` builds the app from defaults only (no env needed) and
its lifespan never runs - `app.openapi()` only introspects the route table.
Regenerate with `uv run python scripts/dump_openapi.py`, then see the README's
Frontend section for the schema.d.ts typegen step.
"""

from __future__ import annotations

import json
from pathlib import Path

from testbench.api import create_app
from testbench.config import BenchConfig

_OUTPUT_PATH = Path(__file__).resolve().parent.parent / "openapi.json"


def main() -> None:
    """Write the app's OpenAPI schema to `_OUTPUT_PATH`, pretty-printed."""
    app = create_app(BenchConfig())
    schema = app.openapi()
    _OUTPUT_PATH.write_text(json.dumps(schema, indent=2) + "\n")


if __name__ == "__main__":
    main()
