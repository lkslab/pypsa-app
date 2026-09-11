"""Validates a figure.json chart artifact: an ECharts option plus its datasets.

Pure and hand-written -- no jsonschema, no ECharts runtime. `validate_figure`
walks the parsed JSON collecting every violation of the artifact contract
(.docs/assistant-chart-figures/spec.md's "Artifact contract" section) before
raising, so a retrying model sees the whole list in one round trip rather than
one finding per retry. The function-only key list it checks strings against
(`echarts_function_keys.json`, produced by Task 1's generator) is root-relative:
a real option can nest a full option under `baseOption` or `options[]`
(ECharts' timeline/media features), so a matched path has that prefix
stripped before the lookup.
"""

from __future__ import annotations

import importlib.resources
import json
from dataclasses import dataclass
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

# Blocked keys, normalized (array indices as `[]`), mapped to their fix
# message. `dataset` accepts a single object or an array (ECharts allows
# both), so both shapes of its `transform` path are listed.
_NO_TRANSFORM_FIX = "remove the transform; send pre-transformed rows in datasets"
_BLOCKED_KEY_FIXES: dict[str, str] = {
    "title.link": "remove title.link; the client owns navigation",
    "title.sublink": "remove title.sublink; the client owns navigation",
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
    """A figure.json that passed every rule: the option plus its datasets."""

    option: dict[str, Any]
    datasets: dict[str, Dataset]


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
    """Drop leading `baseOption.`/`options[].` segments so the list stays root-relative.

    Real options nest a full option under `baseOption` (timeline) or
    `options[]` (media queries); the key list itself never carries these
    prefixes.
    """
    while True:
        if path.startswith("baseOption."):
            path = path[len("baseOption.") :]
        elif path.startswith("options[]."):
            path = path[len("options[].") :]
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


def _walk_option(option: dict[str, Any], findings: list[Finding]) -> None:
    keys_set = _load_function_keys()

    def visit(node: Any, real_path: str, match_path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                child_real = f"{real_path}.{key}"
                child_match = f"{match_path}.{key}" if match_path else key
                _check_node(key, value, child_real, child_match, keys_set, findings)
                visit(value, child_real, child_match)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                visit(item, f"{real_path}[{index}]", f"{match_path}[]")

    visit(option, "option", "")


def _dataset_entries(option: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The `option.dataset` entries, whichever shape (single object or array) it is."""
    raw = option.get("dataset")
    if isinstance(raw, dict):
        return [("option.dataset", raw)]
    if isinstance(raw, list):
        return [
            (f"option.dataset[{i}]", entry)
            for i, entry in enumerate(raw)
            if isinstance(entry, dict)
        ]
    return []


def _check_series_and_datasets(
    option: dict[str, Any], datasets: dict[str, Dataset], findings: list[Finding]
) -> None:
    dataset_ids: set[str] = set()
    for path, entry in _dataset_entries(option):
        entry_id = entry.get("id")
        if not isinstance(entry_id, str):
            continue
        dataset_ids.add(entry_id)
        if "source" not in entry and entry_id not in datasets:
            findings.append(
                Finding(
                    f"{path}.id",
                    f"dataset id {entry_id!r} has no source and is missing from "
                    "datasets",
                    f"add datasets.{entry_id}, or provide an inline source",
                )
            )

    valid_ids = dataset_ids | set(datasets.keys())

    series = option.get("series")
    if not isinstance(series, list):
        return

    if len(series) > _MAX_SERIES:
        findings.append(
            Finding(
                "option.series",
                f"{len(series)} series exceeds the limit of {_MAX_SERIES}",
                "reduce the number of series or split into multiple figures",
            )
        )

    for index, item in enumerate(series):
        if not isinstance(item, dict):
            continue
        path = f"option.series[{index}]"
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
                    f"datasetId {dataset_id!r} does not resolve to any option.dataset "
                    "entry or datasets key",
                    "define a dataset with this id in option.dataset or in datasets",
                )
            )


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

        for row_index, row in enumerate(rows):
            if len(row) != len(columns):
                findings.append(
                    Finding(
                        f"{base}.rows[{row_index}]",
                        f"row length {len(row)} does not match {len(columns)} columns",
                        "make every row's length equal the number of columns",
                    )
                )
            total_cells += len(row)
        datasets[dataset_id] = Dataset(columns=columns, rows=rows)
    return datasets, total_cells


def validate_figure(data: bytes, *, max_bytes: int) -> FigureSpec:
    """Parse and validate a figure.json payload, collecting every finding.

    Raises `FigureSpecError` with the full list on any violation, else
    returns the frozen `FigureSpec`. Only a malformed-JSON or non-object root
    short-circuits early -- everything else is collected before raising, so a
    retrying model sees every problem in one round trip.
    """
    findings: list[Finding] = []
    if len(data) > max_bytes:
        findings.append(
            Finding(
                "",
                f"input is {len(data)} bytes, exceeds the {max_bytes} byte limit",
                "reduce the file size",
            )
        )

    try:
        root = json.loads(data)
    except json.JSONDecodeError as exc:
        findings.append(Finding("", f"invalid JSON: {exc}", "send valid JSON"))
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

    version = root.get("version")
    if version != 1:
        findings.append(
            Finding(
                "version", f"version must be 1, got {version!r}", "set version to 1"
            )
        )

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

    _walk_option(option, findings)
    _check_series_and_datasets(option, datasets, findings)

    if total_cells > _MAX_TOTAL_CELLS:
        findings.append(
            Finding(
                "datasets",
                f"total cells ({total_cells}) exceed the limit of {_MAX_TOTAL_CELLS}",
                "reduce data size or split across multiple figures",
            )
        )

    option_bytes = len(json.dumps(option, separators=(",", ":")).encode())
    if option_bytes > _MAX_OPTION_BYTES:
        findings.append(
            Finding(
                "option",
                f"option JSON is {option_bytes} bytes, over the "
                f"{_MAX_OPTION_BYTES} byte cap",
                "move data into datasets; keep the option to structure and encoding",
            )
        )

    if findings:
        raise FigureSpecError(findings)

    return FigureSpec(option=option, datasets=datasets)
