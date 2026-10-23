"""List the dataset store against the pinned workflow, and fill it.

The store (`<data dir>/cache/datasets/`, `services/datasets/`) keeps the raw
pypsa-eur datasets the input maps read. This prints one row per kept dataset:
the version the pinned fork asks for, whether the store holds it, and its
size. `--fetch` fills what is missing, from a configured backend's
`.datasets/` folder or the data.pypsa.org archive; the capacity factor per
weather cell comes only from a backend (`scripts/precompute_cell_cf.py`).

    uv run python scripts/sync_datasets.py --data-dir ~/.local/share/pypsa-app
    uv run python scripts/sync_datasets.py --data-dir DIR --fetch
    uv run python scripts/sync_datasets.py --data-dir DIR \
        --cutout europe-2018-era5 --fetch
    uv run python scripts/sync_datasets.py --data-dir DIR \
        --from-checkout workflows/pypsa-eur --json

`--from-checkout` reads the pinned versions table and default config from a
fork checkout instead of GitHub raw and writes nothing unless `--fetch` is
given (preflight's read-only mode). Exit 1 when `--fetch` left a dataset
missing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", help="the instance's data dir (DATA_DIR)")
    parser.add_argument("--fetch", action="store_true", help="fill what is missing")
    parser.add_argument("--json", action="store_true", help="print JSON rows")
    parser.add_argument("--pin", help="the fork commit (default: the profile's pin)")
    parser.add_argument(
        "--datasets", nargs="*", help="limit to these datasets (default: all)"
    )
    parser.add_argument(
        "--cutout",
        action="append",
        default=[],
        help="a cutout version of the capacity factor per cell (repeatable)",
    )
    parser.add_argument(
        "--from-checkout",
        help="read the pinned files from this fork checkout, not GitHub raw",
    )
    return parser.parse_args(argv)


def _defaults(args: argparse.Namespace) -> Any:
    from pypsa_app.backend.services.datasets.versions import (  # noqa: PLC0415
        CONFIG_FILE,
        VERSIONS_FILE,
        parse_defaults,
        pinned_defaults,
    )
    from pypsa_app.backend.workflows.profile import get_profile  # noqa: PLC0415

    if not args.from_checkout:
        return pinned_defaults(args.pin)
    root = Path(args.from_checkout).expanduser()
    profile = get_profile("pypsa-eur")
    pin = args.pin or (profile.pinned_ref if profile else "checkout")
    return parse_defaults(
        pin, (root / VERSIONS_FILE).read_text(), (root / CONFIG_FILE).read_text()
    )


def _row(name: str, asked: str | None, defaults: Any, *, fetch: bool) -> dict[str, Any]:
    from pypsa_app.backend.services.datasets.errors import (  # noqa: PLC0415
        DatasetError,
    )
    from pypsa_app.backend.services.datasets.fetch import (  # noqa: PLC0415
        fetch_dataset,
    )
    from pypsa_app.backend.services.datasets.registry import DATASETS  # noqa: PLC0415
    from pypsa_app.backend.services.datasets.store import (  # noqa: PLC0415
        dataset_state,
    )
    from pypsa_app.backend.services.datasets.versions import (  # noqa: PLC0415
        resolve_version,
    )

    try:
        version = resolve_version(DATASETS[name], asked, defaults)
    except DatasetError as exc:
        return {"dataset": name, "status": "unknown", "detail": exc.detail}
    state = dataset_state(name, version)
    status, detail = ("present", "") if state.present else ("missing", "")
    if not state.present and fetch:
        try:
            manifest = fetch_dataset(name, version, defaults=defaults)
        except DatasetError as exc:
            status, detail = "failed", exc.detail
        else:
            state = dataset_state(name, version)
            status, detail = "fetched", manifest.origin
    return {
        "dataset": name,
        "version": version,
        "status": status,
        "bytes": state.size,
        "detail": detail,
    }


def _print(rows: list[dict[str, Any]], store: Path, pin: str, *, as_json: bool) -> None:
    if as_json:
        payload = {"store": str(store), "pin": pin, "rows": rows}
        print(json.dumps(payload))  # noqa: T201
        return
    print(f"store {store}  pin {pin[:10]}")  # noqa: T201
    for row in rows:
        size = f"{row.get('bytes', 0) / 1e6:8.1f} MB"
        line = (
            f"{row['dataset']:22} {row.get('version') or '-':26} "
            f"{row['status']:8} {size}  {row.get('detail', '')}"
        )
        print(line)  # noqa: T201


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if args.data_dir:
        os.environ["DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
    # After DATA_DIR is set: the settings read it at import.
    from pypsa_app.backend.services.datasets.errors import (  # noqa: PLC0415
        DatasetError,
    )
    from pypsa_app.backend.services.datasets.registry import DATASETS  # noqa: PLC0415
    from pypsa_app.backend.services.datasets.store import store_root  # noqa: PLC0415

    try:
        defaults = _defaults(args)
    except (DatasetError, OSError) as exc:
        print(f"cannot read the pinned workflow's datasets: {exc}", file=sys.stderr)  # noqa: T201
        return 1
    rows: list[dict[str, Any]] = []
    for name in args.datasets or list(DATASETS):
        spec = DATASETS.get(name)
        if spec is None:
            rows.append({"dataset": name, "status": "unknown", "detail": "not kept"})
            continue
        asks = (args.cutout or [None]) if spec.synthetic else [None]
        rows.extend(_row(name, asked, defaults, fetch=args.fetch) for asked in asks)
    _print(rows, store_root(), defaults.pin, as_json=args.json)
    unknown = any(r["status"] == "unknown" and "version" not in r for r in rows)
    return 1 if unknown or any(r["status"] == "failed" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
