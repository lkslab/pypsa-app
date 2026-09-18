"""Validates a figure.json chart artifact: an ECharts option plus its datasets.

Pure and hand-written -- no jsonschema, no ECharts runtime. `validate_figure`
walks the parsed JSON collecting every violation of the artifact contract
(.docs/assistant-chart-figures/spec.md's "Artifact contract" section) before
raising, so a retrying model sees the whole list in one round trip rather than
one finding per retry. Two things short-circuit instead: a payload over
`max_bytes`, and JSON too malformed or too deeply nested to parse -- both
raise immediately, since there is no structure left to usefully inspect.

The function-only key list it checks strings against (`echarts_function_keys.json`,
generated from the echarts types) is root-relative. A real option can nest a full
option under `baseOption`, `options[]` (ECharts' timeline feature) or
`media[].option` (media queries), so a matched path has that prefix stripped
before the lookup. The series/dataset structural checks (type whitelist,
series cap, datasetId resolution) run against each of those roots too, not
just the top-level option.
"""

from __future__ import annotations

import importlib.resources
import json
from dataclasses import dataclass, field
from typing import Any, cast

from pypsa_app.backend.errors import DomainError

# The ECharts 6 series type names (option.series[].type), spanning `charts.d.ts`
# in the installed echarts package -- including `chord`, which ships as a real
# installable chart (ChordChart) even though most docs samples skip it.
SERIES_TYPES: frozenset[str] = frozenset(
    {
        "bar",
        "boxplot",
        "candlestick",
        "chord",
        "custom",
        "effectScatter",
        "funnel",
        "gauge",
        "graph",
        "heatmap",
        "line",
        "lines",
        "map",
        "parallel",
        "pictorialBar",
        "pie",
        "radar",
        "sankey",
        "scatter",
        "sunburst",
        "themeRiver",
        "tree",
        "treemap",
    }
)

_MAX_OPTION_BYTES = 256 * 1024
_MAX_TOTAL_CELLS = 200_000
_MAX_SERIES = 50
# The chart slot height a figure may ask the card for, in px.
MIN_HEIGHT = 240
MAX_HEIGHT = 960
DEFAULT_HEIGHT = 360
# Coordinate pairs across every map a figure carries; a clustered pypsa-eur
# regions file simplified for the web is a few thousand.
_MAX_MAP_POINTS = 300_000
_GEOMETRY_TYPES = frozenset({"Polygon", "MultiPolygon"})
# Well below Python's default recursion limit, so the walker's own recursive
# descent never risks a RecursionError -- it just stops descending and files
# one finding instead.
_MAX_WALK_DEPTH = 64

# Blocked keys, normalized (array indices as `[]`), mapped to their fix
# message. `dataset` and `title` each accept a single object or an array
# (ECharts allows both), so both shapes of their blocked paths are listed.
_NO_TRANSFORM_FIX = "remove the transform; send pre-transformed rows in datasets"
_NO_LINK_FIX = "remove title.link; the client owns navigation"
_NO_SUBLINK_FIX = "remove title.sublink; the client owns navigation"
_BLOCKED_KEY_FIXES: dict[str, str] = {
    "title.link": _NO_LINK_FIX,
    "title.sublink": _NO_SUBLINK_FIX,
    "title[].link": _NO_LINK_FIX,
    "title[].sublink": _NO_SUBLINK_FIX,
    "toolbox": "remove toolbox; the client provides its own chart controls",
    "graphic": "remove graphic; custom shapes and DOM injection are not supported",
    "dataset.transform": _NO_TRANSFORM_FIX,
    "dataset[].transform": _NO_TRANSFORM_FIX,
}

_KEYS_RESOURCE = "echarts_function_keys.json"
_keys_cache: frozenset[str] | None = None


@dataclass(frozen=True)
class Finding:
    """One rule violation: where, what, and how to fix it."""

    path: str
    message: str
    fix: str


@dataclass(frozen=True)
class Dataset:
    """One `datasets` entry: a column-name header plus its rows."""

    columns: list[str]
    rows: list[list[Any]]


@dataclass(frozen=True)
class FigureSpec:
    """A figure.json that passed every rule: the option, its datasets, the
    chart height it asks for and the GeoJSON maps the client registers."""

    option: dict[str, Any]
    datasets: dict[str, Dataset]
    height: int = DEFAULT_HEIGHT
    maps: dict[str, Any] = field(default_factory=dict)


class FigureSpecError(DomainError):
    """figure.json failed validation. Carries every finding, not just the first."""

    status_code = 422

    def __init__(self, findings: list[Finding]) -> None:
        self.findings = findings
        detail = f"figure.json rejected: {len(findings)} findings"
        super().__init__(detail, status_code=422)


def render_findings(findings: list[Finding]) -> str:
    """One line per finding: "<path>: <message>. <fix>"."""
    return "\n".join(f"{f.path}: {f.message}. {f.fix}" for f in findings)


def _load_function_keys() -> frozenset[str]:
    global _keys_cache  # noqa: PLW0603
    if _keys_cache is None:
        package = "pypsa_app.backend.services.agent"
        text = importlib.resources.files(package).joinpath(_KEYS_RESOURCE).read_text()
        payload = json.loads(text)
        _keys_cache = frozenset(payload["keys"])
    return _keys_cache


def _strip_root(path: str) -> str:
    """Drop a leading nested-option-root prefix so the list stays root-relative.

    Real options nest a full option under `baseOption` (timeline), `options[]`
    (timeline, one entry per frame) or `media[].option` (media queries). The
    key list itself never carries these prefixes.
    """
    while True:
        if path.startswith("baseOption."):
            path = path[len("baseOption.") :]
        elif path.startswith("options[]."):
            path = path[len("options[].") :]
        elif path.startswith("media[].option."):
            path = path[len("media[].option.") :]
        else:
            return path


def _check_node(
    key: str,
    value: Any,
    real_path: str,
    match_path: str,
    keys_set: frozenset[str],
    findings: list[Finding],
) -> None:
    stripped = _strip_root(match_path)

    if stripped in _BLOCKED_KEY_FIXES:
        findings.append(
            Finding(
                real_path, f"'{stripped}' is not allowed", _BLOCKED_KEY_FIXES[stripped]
            )
        )

    if key == "formatter" and isinstance(value, str) and "<" in value:
        findings.append(
            Finding(
                real_path,
                "formatter templates may not contain '<'",
                "remove '<'; use plain text and {a}/{b}/{c} tokens",
            )
        )

    if isinstance(value, str) and value.startswith("image://"):
        findings.append(
            Finding(
                real_path,
                "image:// URLs are not allowed",
                "use a built-in symbol name, or omit the icon",
            )
        )

    if key == "backgroundColor":
        findings.append(
            Finding(
                real_path,
                "backgroundColor is theme-owned",
                "remove backgroundColor; the client applies the light/dark theme",
            )
        )

    if stripped in keys_set and isinstance(value, str):
        fix = (
            "use the sibling 'formatter' key with a template string like '{b}: {c}'"
            if stripped.endswith("valueFormatter")
            else f"remove '{key}'; it only accepts a function, which cannot be JSON"
        )
        findings.append(
            Finding(real_path, f"'{key}' only accepts a function, not a string", fix)
        )


def _walk_option(option: dict[str, Any], findings: list[Finding]) -> bool:
    """Recursively check every key in `option`. Returns whether the depth cap fired.

    The caller uses that to skip further recursive processing (e.g.
    `json.dumps` for the size cap) of a payload already known to nest too
    deeply to safely process.
    """
    keys_set = _load_function_keys()
    depth_exceeded = False

    def visit(node: Any, real_path: str, match_path: str, depth: int) -> None:
        nonlocal depth_exceeded
        if depth > _MAX_WALK_DEPTH:
            if not depth_exceeded:
                findings.append(
                    Finding(
                        real_path,
                        f"option nesting exceeds the depth limit of {_MAX_WALK_DEPTH}",
                        "flatten the structure",
                    )
                )
                depth_exceeded = True
            return
        if isinstance(node, dict):
            for key, value in node.items():
                child_real = f"{real_path}.{key}"
                child_match = f"{match_path}.{key}" if match_path else key
                _check_node(key, value, child_real, child_match, keys_set, findings)
                visit(value, child_real, child_match, depth + 1)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                visit(item, f"{real_path}[{index}]", f"{match_path}[]", depth + 1)

    visit(option, "option", "", 0)
    return depth_exceeded


def _option_roots(
    option: dict[str, Any], findings: list[Finding]
) -> list[tuple[str, dict[str, Any]]]:
    """Every full-option subtree a model might have written.

    Besides the top-level option itself, ECharts nests a complete second (or
    more) option under `baseOption` (timeline), each entry of `options[]`
    (timeline, one per frame) and each `media[].option` (media queries) --
    the series/dataset structural checks need to run against all of them, not
    just the top level. A malformed entry (not an object where one is
    required) is reported as a finding rather than silently dropped, so a
    typo'd `options`/`media` array doesn't just vanish from validation.
    """
    roots: list[tuple[str, dict[str, Any]]] = [("option", option)]

    base_option = option.get("baseOption")
    if isinstance(base_option, dict):
        roots.append(("option.baseOption", base_option))

    options_list = option.get("options")
    if isinstance(options_list, list):
        for i, item in enumerate(options_list):
            path = f"option.options[{i}]"
            if isinstance(item, dict):
                roots.append((path, item))
            else:
                findings.append(
                    Finding(
                        path,
                        "options[] entry must be an object",
                        "provide an option object",
                    )
                )

    media_list = option.get("media")
    if isinstance(media_list, list):
        for i, item in enumerate(media_list):
            path = f"option.media[{i}].option"
            nested = item.get("option") if isinstance(item, dict) else None
            if isinstance(nested, dict):
                roots.append((path, nested))
            else:
                findings.append(
                    Finding(
                        path,
                        "media[].option must be an object",
                        "provide option as a JSON object",
                    )
                )

    return roots


def _dataset_entries(
    root_option: dict[str, Any], root_path: str
) -> list[tuple[str, Any]]:
    """The `option.dataset` entries under one option root, whichever shape it is."""
    raw = root_option.get("dataset")
    if isinstance(raw, dict):
        return [(f"{root_path}.dataset", raw)]
    if isinstance(raw, list):
        return [(f"{root_path}.dataset[{i}]", entry) for i, entry in enumerate(raw)]
    return []


def _check_dataset_ids(
    root_option: dict[str, Any],
    root_path: str,
    datasets: dict[str, Dataset],
    findings: list[Finding],
    *,
    is_top_level: bool,
) -> set[str]:
    """Flags malformed dataset entries/ids and returns the ids this root declares.

    The client (bindFigure) only fills a source-less `option.dataset` entry
    from the `datasets` map at the *top-level* option root -- a matching
    entry under `baseOption`/`options[]`/`media[].option` never gets bound,
    even when its id is a valid `datasets` key, so such an entry must carry
    its own inline `source` instead.
    """
    dataset_ids: set[str] = set()
    for path, entry in _dataset_entries(root_option, root_path):
        if not isinstance(entry, dict):
            findings.append(
                Finding(
                    path,
                    "dataset entry must be an object",
                    "provide {id, source} or {id} referencing datasets",
                )
            )
            continue
        entry_id = entry.get("id")
        if entry_id is None:
            continue
        if not isinstance(entry_id, str):
            findings.append(
                Finding(
                    f"{path}.id",
                    f"dataset id must be a string, got {entry_id!r}",
                    "use a string id",
                )
            )
            continue
        dataset_ids.add(entry_id)
        if "source" in entry:
            continue
        if not is_top_level:
            findings.append(
                Finding(
                    f"{path}.id",
                    f"dataset id {entry_id!r} has no inline source; the client "
                    "only fills rows from datasets into the top-level "
                    "option.dataset",
                    "add an inline source to this dataset entry, or move it to "
                    "the top-level option.dataset",
                )
            )
        elif entry_id not in datasets:
            findings.append(
                Finding(
                    f"{path}.id",
                    f"dataset id {entry_id!r} has no source and is missing from "
                    "datasets",
                    f"add datasets.{entry_id}, or provide an inline source",
                )
            )
    return dataset_ids


def _check_series(
    root_option: dict[str, Any],
    root_path: str,
    valid_ids: set[str],
    findings: list[Finding],
) -> None:
    raw_series = root_option.get("series")
    if raw_series is None:
        return
    if isinstance(raw_series, dict):
        series_list: list[Any] = [raw_series]
    elif isinstance(raw_series, list):
        series_list = raw_series
    else:
        findings.append(
            Finding(
                f"{root_path}.series",
                "series must be an object or an array of objects",
                "provide one series object, or an array of them",
            )
        )
        return

    if len(series_list) > _MAX_SERIES:
        findings.append(
            Finding(
                f"{root_path}.series",
                f"{len(series_list)} series exceeds the limit of {_MAX_SERIES}",
                "reduce the number of series or split into multiple figures",
            )
        )

    for index, item in enumerate(series_list):
        # A single-object `series` reports at `<root>.series`, an array
        # reports at `<root>.series[<index>]`.
        path = (
            f"{root_path}.series"
            if isinstance(raw_series, dict)
            else f"{root_path}.series[{index}]"
        )
        if not isinstance(item, dict):
            findings.append(
                Finding(
                    path,
                    "series entry must be an object",
                    "provide a series object with a 'type'",
                )
            )
            continue
        series_type = item.get("type")
        if series_type not in SERIES_TYPES:
            message = (
                "series is missing 'type'"
                if "type" not in item
                else f"unknown series type {series_type!r}"
            )
            findings.append(
                Finding(
                    f"{path}.type",
                    message,
                    "set 'type' to one of the supported ECharts series types",
                )
            )
        dataset_id = item.get("datasetId")
        if dataset_id is not None and dataset_id not in valid_ids:
            findings.append(
                Finding(
                    f"{path}.datasetId",
                    f"datasetId {dataset_id!r} does not resolve to any "
                    "option.dataset entry",
                    f'add {{"id": {dataset_id!r}, "source": [...]}} to option.dataset '
                    "in this option root, or add it to the top-level "
                    "option.dataset to be filled from datasets -- a datasets map "
                    "entry alone is not enough",
                )
            )


def _check_series_and_datasets(
    option: dict[str, Any], datasets: dict[str, Dataset], findings: list[Finding]
) -> None:
    """Runs the series/dataset structural checks against every option root.

    A series' `datasetId` must resolve to an id declared under some root's
    `option.dataset` -- the union across ALL roots, not just its own, since
    ECharts merges `options[]`/`media[].option` onto `baseOption` at runtime
    and a series in one root can legitimately bind to a dataset entry written
    in another. A `datasets` map key alone does not count: the client
    (bindFigure) only fills rows into dataset entries that already exist
    under `option.dataset`, so a `datasetId` with no matching entry there
    binds to nothing.
    """
    roots = _option_roots(option, findings)
    all_dataset_ids: set[str] = set()
    for root_path, root_option in roots:
        all_dataset_ids |= _check_dataset_ids(
            root_option,
            root_path,
            datasets,
            findings,
            is_top_level=root_path == "option",
        )
    for root_path, root_option in roots:
        _check_series(root_option, root_path, all_dataset_ids, findings)


def _validate_datasets(
    datasets_raw: dict[str, Any], findings: list[Finding]
) -> tuple[dict[str, Dataset], int]:
    datasets: dict[str, Dataset] = {}
    total_cells = 0
    for dataset_id, raw in datasets_raw.items():
        base = f"datasets.{dataset_id}"
        if not isinstance(raw, dict):
            findings.append(
                Finding(
                    base,
                    "dataset must be an object with 'columns' and 'rows'",
                    "provide {columns: [...], rows: [[...], ...]}",
                )
            )
            continue

        columns = raw.get("columns")
        rows = raw.get("rows")
        columns_ok = isinstance(columns, list) and all(
            isinstance(c, str) for c in columns
        )
        if not columns_ok:
            findings.append(
                Finding(
                    f"{base}.columns",
                    "columns must be a list of strings",
                    "provide columns as a list of column-name strings",
                )
            )
        rows_ok = isinstance(rows, list) and all(isinstance(r, list) for r in rows)
        if not rows_ok:
            findings.append(
                Finding(
                    f"{base}.rows",
                    "rows must be a list of lists",
                    "provide rows as a list of row arrays",
                )
            )
        if not (columns_ok and rows_ok):
            continue
        columns = cast("list[str]", columns)
        rows = cast("list[list[Any]]", rows)

        mismatched: list[int] = []
        for row_index, row in enumerate(rows):
            if len(row) != len(columns):
                mismatched.append(row_index)
            total_cells += len(row)
        if mismatched:
            # Capped per dataset at one specific finding plus a count, not one
            # finding per row -- a wide dataset can otherwise flood a
            # retrying model with thousands of near-identical findings.
            first = mismatched[0]
            findings.append(
                Finding(
                    f"{base}.rows[{first}]",
                    f"row length {len(rows[first])} does not match "
                    f"{len(columns)} columns",
                    "make every row's length equal the number of columns",
                )
            )
            if len(mismatched) > 1:
                findings.append(
                    Finding(
                        f"{base}.rows",
                        f"{len(mismatched) - 1} more row(s) also mismatch the "
                        "column count",
                        "make every row's length equal the number of columns",
                    )
                )
        datasets[dataset_id] = Dataset(columns=columns, rows=rows)
    return datasets, total_cells


def _check_height(root: dict[str, Any], findings: list[Finding]) -> int:
    """The chart height the figure asks for, defaulted; a finding when malformed."""
    height = root.get("height")
    if height is None:
        return DEFAULT_HEIGHT
    if (
        isinstance(height, int)
        and not isinstance(height, bool)
        and MIN_HEIGHT <= height <= MAX_HEIGHT
    ):
        return height
    findings.append(
        Finding(
            "height",
            f"height must be an integer between {MIN_HEIGHT} and {MAX_HEIGHT}, "
            f"got {height!r}",
            "set height in px within that range, or omit it",
        )
    )
    return DEFAULT_HEIGHT


def _count_points(coords: Any) -> int:
    """Coordinate pairs in a (Multi)Polygon coordinates array."""
    if not isinstance(coords, list):
        return 0
    if coords and isinstance(coords[0], (int, float)):
        return 1
    return sum(_count_points(c) for c in coords)


def _validate_maps(maps_raw: dict[str, Any], findings: list[Finding]) -> dict[str, Any]:
    """The `maps` block: named GeoJSON FeatureCollections the client registers.

    Every feature must be a Polygon or MultiPolygon carrying a `properties.name`
    string, the key a `map` series' data and the tooltip refer to a region by.
    """
    maps: dict[str, Any] = {}
    total_points = 0
    for name, collection in maps_raw.items():
        base = f"maps.{name}"
        if (
            not isinstance(collection, dict)
            or collection.get("type") != "FeatureCollection"
            or not isinstance(collection.get("features"), list)
        ):
            findings.append(
                Finding(
                    base,
                    "map must be a GeoJSON FeatureCollection",
                    'provide {"type": "FeatureCollection", "features": [...]}',
                )
            )
            continue
        ok = True
        for index, feature in enumerate(collection["features"]):
            path = f"{base}.features[{index}]"
            geometry = feature.get("geometry") if isinstance(feature, dict) else None
            props = feature.get("properties") if isinstance(feature, dict) else None
            if (
                not isinstance(geometry, dict)
                or geometry.get("type") not in _GEOMETRY_TYPES
            ):
                findings.append(
                    Finding(
                        path,
                        "feature geometry must be a Polygon or MultiPolygon",
                        "drop the feature or convert its geometry",
                    )
                )
                ok = False
                continue
            if not isinstance(props, dict) or not isinstance(props.get("name"), str):
                findings.append(
                    Finding(
                        f"{path}.properties.name",
                        "feature must carry a string properties.name",
                        "name every region; map series data matches on it",
                    )
                )
                ok = False
            total_points += _count_points(geometry.get("coordinates"))
        if ok:
            maps[name] = collection
    if total_points > _MAX_MAP_POINTS:
        findings.append(
            Finding(
                "maps",
                f"maps carry {total_points} coordinate pairs, over the "
                f"{_MAX_MAP_POINTS} cap",
                "simplify the geometry (shapely simplify) before writing it",
            )
        )
    return maps


def _check_map_references(
    option: dict[str, Any], maps: dict[str, Any], findings: list[Finding]
) -> None:
    """Every map name the option uses must be one the figure carries, and a
    series placed on the geo coordinate system needs a geo component."""
    for root_path, root_option in _option_roots(option, []):
        geo_entries = root_option.get("geo")
        geo_list = (
            geo_entries
            if isinstance(geo_entries, list)
            else [geo_entries]
            if isinstance(geo_entries, dict)
            else []
        )
        has_geo = bool(geo_list)
        for index, entry in enumerate(geo_list):
            path = (
                f"{root_path}.geo[{index}].map"
                if isinstance(geo_entries, list)
                else f"{root_path}.geo.map"
            )
            _check_map_name(entry, path, maps, findings)
        raw_series = root_option.get("series")
        series_list = (
            raw_series
            if isinstance(raw_series, list)
            else [raw_series]
            if isinstance(raw_series, dict)
            else []
        )
        for index, item in enumerate(series_list):
            if not isinstance(item, dict):
                continue
            path = (
                f"{root_path}.series[{index}]"
                if isinstance(raw_series, list)
                else f"{root_path}.series"
            )
            if item.get("type") == "map":
                _check_map_name(item, f"{path}.map", maps, findings)
            if item.get("coordinateSystem") == "geo" and not has_geo:
                findings.append(
                    Finding(
                        f"{path}.coordinateSystem",
                        "series uses the geo coordinate system but the option "
                        "has no geo component",
                        "add option.geo naming one of the figure's maps",
                    )
                )


def _check_map_name(
    entry: Any, path: str, maps: dict[str, Any], findings: list[Finding]
) -> None:
    if not isinstance(entry, dict):
        return
    name = entry.get("map")
    if (name is None and path.endswith(".geo.map")) or name in maps:
        return
    findings.append(
        Finding(
            path,
            f"map {name!r} is not one of the figure's maps",
            "add the GeoJSON under maps.<name> at the top level of the figure",
        )
    )


def _check_version(root: dict[str, Any], findings: list[Finding]) -> None:
    # bool is an int subclass in Python (`True == 1`), so an isinstance guard
    # is needed to keep both it and floats like 1.0 out.
    version = root.get("version")
    is_exactly_one = (
        isinstance(version, int) and not isinstance(version, bool) and version == 1
    )
    if not is_exactly_one:
        findings.append(
            Finding(
                "version", f"version must be 1, got {version!r}", "set version to 1"
            )
        )


def _check_option_size(
    option: dict[str, Any], findings: list[Finding], *, depth_exceeded: bool
) -> None:
    # A payload already flagged as too deeply nested is rejected regardless, so
    # skip re-serializing it here too, since json.dumps recurses the same way
    # the walker does. The RecursionError guard is a second line of defense
    # for structures deep enough to trip the encoder without tripping the
    # walker's own (much lower) depth cap.
    if depth_exceeded:
        return
    try:
        option_bytes = len(json.dumps(option, separators=(",", ":")).encode())
    except RecursionError:
        findings.append(
            Finding(
                "option",
                "option is nested too deeply to serialize",
                "flatten the structure",
            )
        )
        return
    if option_bytes > _MAX_OPTION_BYTES:
        findings.append(
            Finding(
                "option",
                f"option JSON is {option_bytes} bytes, over the "
                f"{_MAX_OPTION_BYTES} byte cap",
                "move data into datasets; keep the option to structure and encoding",
            )
        )


def validate_figure(data: bytes, *, max_bytes: int) -> FigureSpec:
    """Parse and validate a figure.json payload, collecting every finding.

    Raises `FigureSpecError` with the full list on any violation, else
    returns the frozen `FigureSpec`. Two things short-circuit instead of
    collecting: an oversized payload, and JSON too malformed or too deeply
    nested to parse -- neither leaves anything useful left to inspect, so
    each raises immediately with its one finding rather than paying to parse
    or walk a payload already known to be rejected.
    """
    if len(data) > max_bytes:
        finding = Finding(
            "",
            f"input is {len(data)} bytes, exceeds the {max_bytes} byte limit",
            "reduce the file size",
        )
        raise FigureSpecError([finding])

    findings: list[Finding] = []
    try:
        root = json.loads(data)
    except json.JSONDecodeError as exc:
        findings.append(Finding("", f"invalid JSON: {exc}", "send valid JSON"))
        raise FigureSpecError(findings) from exc
    except RecursionError as exc:
        findings.append(
            Finding(
                "",
                "JSON is nested too deeply to parse",
                "flatten the structure",
            )
        )
        raise FigureSpecError(findings) from exc

    if not isinstance(root, dict):
        findings.append(
            Finding(
                "",
                "root must be a JSON object",
                "wrap the payload in an object with version/option/datasets",
            )
        )
        raise FigureSpecError(findings)

    _check_version(root, findings)

    raw_option = root.get("option")
    option: dict[str, Any] = raw_option if isinstance(raw_option, dict) else {}
    if not isinstance(raw_option, dict):
        findings.append(
            Finding(
                "option",
                "option is missing or not an object",
                "provide option as a JSON object",
            )
        )

    raw_datasets = root.get("datasets", {})
    datasets_raw: dict[str, Any] = (
        raw_datasets if isinstance(raw_datasets, dict) else {}
    )
    if not isinstance(raw_datasets, dict):
        findings.append(
            Finding(
                "datasets",
                "datasets must be an object",
                "provide datasets as an object of {id: {columns, rows}}",
            )
        )

    datasets, total_cells = _validate_datasets(datasets_raw, findings)

    raw_maps = root.get("maps", {})
    maps_raw: dict[str, Any] = raw_maps if isinstance(raw_maps, dict) else {}
    if not isinstance(raw_maps, dict):
        findings.append(
            Finding(
                "maps",
                "maps must be an object",
                "provide maps as an object of {name: FeatureCollection}",
            )
        )
    maps = _validate_maps(maps_raw, findings)
    height = _check_height(root, findings)

    depth_exceeded = _walk_option(option, findings)
    _check_series_and_datasets(option, datasets, findings)
    _check_map_references(option, maps, findings)

    if total_cells > _MAX_TOTAL_CELLS:
        findings.append(
            Finding(
                "datasets",
                f"total cells ({total_cells}) exceed the limit of {_MAX_TOTAL_CELLS}",
                "reduce data size or split across multiple figures",
            )
        )

    _check_option_size(option, findings, depth_exceeded=depth_exceeded)

    if findings:
        raise FigureSpecError(findings)

    return FigureSpec(option=option, datasets=datasets, height=height, maps=maps)
