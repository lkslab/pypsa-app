"""Chart presentation knobs: a typed `style` block and an allowlisted ECharts patch."""

import json
import math
import re
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    GetJsonSchemaHandler,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from pypsa_app.backend.schemas.json_value import JsonValue

__all__ = [
    "AxesStyle",
    "AxisStyle",
    "ChartStyle",
    "Presentation",
    "StyleLine",
    "check_patch",
    "is_colour",
    "refuse_off_form",
]

_ALLOWLIST: dict[str, Any] = json.loads(
    Path(__file__).with_name("echarts_allowlist.json").read_text(encoding="utf-8")
)
_NAMED_COLOURS = frozenset(_ALLOWLIST["named_colors"])
_REFUSED_KEYS = frozenset(_ALLOWLIST["refused_keys"])
_REFUSED_ROOTS = frozenset(_ALLOWLIST["refused_roots"])
_REFUSED_SUBSTRINGS = tuple(_ALLOWLIST["refused_substrings"])
_SINGLE_OR_LIST = frozenset(_ALLOWLIST["single_or_list"])
_PATHS: dict[str, Any] = _ALLOWLIST["paths"]
_MATCH_KEY = _ALLOWLIST["match"]["series"]

_NUM = r"\s*[+-]?(?:\d+\.?\d*|\.\d+)%?\s*"
_COLOUR_RE = re.compile(
    r"#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})"
    rf"|(?:rgb|hsl)a?\({_NUM}(?:,{_NUM}){{2,3}}\)",
    re.IGNORECASE,
)


def is_colour(value: str) -> bool:
    """Whether `value` is a CSS named, hex, rgb(a) or hsl(a) colour."""
    return value.lower() in _NAMED_COLOURS or _COLOUR_RE.fullmatch(value) is not None


class AxisStyle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = Field(default=None, description="Lower bound of the axis.")
    max: float | None = Field(default=None, description="Upper bound of the axis.")
    log: bool = Field(default=False, description="A logarithmic scale.")


class AxesStyle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: AxisStyle | None = None
    y: AxisStyle | None = None
    y2: AxisStyle | None = Field(
        default=None, description="The secondary y axis, where the chart has one."
    )


class StyleLine(BaseModel):
    """A numeric reference line across the plot."""

    model_config = ConfigDict(extra="forbid")

    value: float | str = Field(
        description="Where the line sits; a string (a category or timestamp) "
        "only on axis `x`."
    )
    axis: Literal["x", "y"] = Field(
        default="y", description="`y` draws a horizontal line, `x` a vertical one."
    )
    label: str | None = Field(
        default=None, max_length=80, description="Text drawn on the line."
    )


class ChartStyle(BaseModel):
    """Common presentation knobs, applied after the form is drawn."""

    model_config = ConfigDict(extra="forbid")

    colors: dict[str, str] = Field(
        default_factory=dict,
        max_length=24,
        description="Series name to colour: a CSS name, #hex, rgb() or hsl().",
    )
    axes: AxesStyle | None = Field(
        default=None, description="Axis range and log scale."
    )
    sort: Literal["asc", "desc", "alpha"] | None = Field(
        default=None, description="Order of the categories: by value or by name."
    )
    series_order: list[str] = Field(
        default_factory=list,
        max_length=24,
        description="Series names in the order to draw them; others follow.",
    )
    legend: Literal["bottom", "right", "hidden"] | None = Field(
        default=None, description="Legend placement."
    )
    height: int | None = Field(
        default=None, ge=240, le=960, description="Chart height in pixels."
    )
    lines: list[StyleLine] = Field(
        default_factory=list,
        max_length=8,
        description="Numeric reference lines; only on the cartesian forms that "
        "list `lines`.",
    )


def _drop_serialization(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip `serialization` down the wrapper chain (validators wrap the model)."""
    plain = {k: v for k, v in schema.items() if k != "serialization"}
    if isinstance(plain.get("schema"), dict):
        plain["schema"] = _drop_serialization(plain["schema"])
    return plain


class Presentation(BaseModel):
    """Mixin giving a definition variant its `style` block and `echarts` patch."""

    style: ChartStyle | None = Field(
        default=None,
        description="Presentation knobs: colours, axis range or log scale, sort, "
        "series order, legend, height and reference lines.",
    )
    echarts: dict[str, JsonValue] | None = Field(
        default=None,
        description="An ECharts option patch merged over the drawn chart, for what "
        "`style` cannot say. Only allowlisted paths (series styling by series name, "
        "axis names and bounds, grid margins, animation); anything else is refused "
        f"with its path. At most {_ALLOWLIST['max_bytes']} bytes.",
    )

    @model_serializer(mode="wrap")
    def _omit_absent(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Leave `style` and `echarts` out of a dump while they are unset."""
        data: dict[str, Any] = handler(self)
        for name in ("style", "echarts"):
            if data.get(name) is None:
                data.pop(name, None)
        return data

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        """Keep the model's schema, not the serializer's `dict` return annotation."""
        return handler(cast("CoreSchema", _drop_serialization(dict(core_schema))))

    @model_validator(mode="after")
    def _check_presentation(self) -> Self:
        if self.style is not None:
            self._check_style(self.style)
        if self.echarts is not None:
            check_patch(self.echarts)
        return self

    def _check_style(self, style: ChartStyle) -> None:
        if style.lines:
            refuse_off_form(self, "lines", "draws no reference lines")
        for name, colour in style.colors.items():
            if not is_colour(colour):
                msg = f"style.colors.{name}: {colour!r} is not a colour"
                raise ValueError(msg)
        for i, line in enumerate(style.lines):
            if isinstance(line.value, str) and line.axis == "y":
                msg = (
                    f"style.lines[{i}].value: a string value needs axis 'x', "
                    "the y axis takes a number"
                )
                raise ValueError(msg)


def refuse_off_form(
    definition: Any,
    knob: Literal["facets", "marks", "lines", "layout"],
    name: str,
) -> None:
    """Raise `ValueError` when the form has no `knob`, naming the forms that do."""
    if getattr(definition.FORMS[definition.form], knob):
        return
    allowed = [n for n, rule in definition.FORMS.items() if getattr(rule, knob)]
    if knob == "facets":
        msg = (
            f"source {definition.source!r} form {definition.form!r} draws no "
            f"facets; facets work on {definition.source}'s forms {allowed}"
        )
    else:
        msg = f"form {definition.form!r} {name}; {knob} works on the forms {allowed}"
    raise ValueError(msg)


def _walk(node: Any, concrete: str, norm: str) -> list[tuple[str, str, Any]]:
    """Every node below `node` as (concrete path, normalised path, value)."""
    out: list[tuple[str, str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            sep = "." if concrete else ""
            nsep = "." if norm else ""
            out.append((f"{concrete}{sep}{key}", f"{norm}{nsep}{key}", value))
            out.extend(_walk(value, f"{concrete}{sep}{key}", f"{norm}{nsep}{key}"))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            out.append((f"{concrete}[{i}]", f"{norm}[]", value))
            out.extend(_walk(value, f"{concrete}[{i}]", f"{norm}[]"))
    return out


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _leaf_error(rule: Any, value: Any) -> str | None:
    """Why `value` does not fit the leaf `rule`, or None."""
    if isinstance(rule, dict):
        if value in rule["enum"] and isinstance(value, str):
            return None
        return f"must be one of {rule['enum']}"
    if rule == "number":
        return None if _is_number(value) else "must be a finite number"
    if rule == "boolean":
        return None if isinstance(value, bool) else "must be true or false"
    if rule == "color":
        ok = isinstance(value, str) and is_colour(value)
        return None if ok else "must be a CSS named, hex, rgb() or hsl() colour"
    return None if isinstance(value, str) else "must be a string"


def check_patch(patch: dict[str, Any]) -> None:
    """Raise `ValueError` naming the first path of `patch` the allowlist refuses."""
    size = len(
        json.dumps(patch, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    if size > _ALLOWLIST["max_bytes"]:
        msg = f"echarts: patch is {size} bytes, the cap is {_ALLOWLIST['max_bytes']}"
        raise ValueError(msg)

    # An axis given as one object counts as the list's first entry.
    root = {
        key: [value] if key in _SINGLE_OR_LIST and isinstance(value, dict) else value
        for key, value in patch.items()
    }
    nodes = _walk(root, "", "")

    _check_names(nodes)
    leaves = [n for n in nodes if not isinstance(n[2], dict | list) or not n[2]]
    for concrete, norm, _ in leaves:
        if norm not in _PATHS:
            _refuse(concrete, "is not an allowed path")
    for concrete, norm, value in leaves:
        reason = _leaf_error(_PATHS[norm], value)
        if reason:
            _refuse(concrete, reason)
    for i, entry in enumerate(root.get("series", [])):
        name = entry.get(_MATCH_KEY) if isinstance(entry, dict) else None
        if not isinstance(name, str):
            _refuse(f"series[{i}]", f"needs a string {_MATCH_KEY!r} to match it")


def _check_names(nodes: list[tuple[str, str, Any]]) -> None:
    """Refuse a banned key, a banned root and a banned substring, in that order."""
    for concrete, _, _ in nodes:
        last = concrete.rsplit(".", 1)[-1]
        if last in _REFUSED_KEYS:
            _refuse(concrete, f"{last!r} is not allowed")
    for concrete, _, _ in nodes:
        if concrete in _REFUSED_ROOTS:
            _refuse(concrete, "the chart owns this; it is not patchable")
    for concrete, _, value in nodes:
        if not isinstance(value, str):
            continue
        for bad in _REFUSED_SUBSTRINGS:
            if bad in value.lower():
                _refuse(concrete, f"{bad!r} is not allowed in a value")


def _refuse(path: str, reason: str) -> None:
    msg = f"echarts.{path}: {reason}"
    raise ValueError(msg)
