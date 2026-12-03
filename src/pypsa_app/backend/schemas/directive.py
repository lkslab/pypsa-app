"""The report directive grammar: attributes, leaf lines and inline refs.

One attribute syntax, `key="v"` (also `'v'` or a bare word), backs the leaf line
`::name{...}` (`::chart{...}`) and the inline entity ref `:run{id="..."}`. Quoted
values backslash-escape the quote, `\\` and newline (`\\n`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import TypeAdapter, ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartDefinition

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

__all__ = [
    "ENTITY_REF_KINDS",
    "EntityRef",
    "ParsedLeaf",
    "chart_directive",
    "definition_from_attrs",
    "definition_payload",
    "directive_networks",
    "entity_ref",
    "format_attrs",
    "leaf_line",
    "network_ref",
    "parse_attrs",
    "parse_chart_directives",
    "parse_entity_ref_offsets",
    "parse_leaf_lines",
    "report_ref",
    "run_ref",
]

_ATTR_RE = re.compile(
    r"""([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|(\S*))"""
)
_UNESCAPE_RE = re.compile(r"\\(.)")


def _unescape(raw: str) -> str:
    return _UNESCAPE_RE.sub(lambda m: "\n" if m.group(1) == "n" else m.group(1), raw)


def _quote(value: str) -> str:
    """Single quotes when the value holds a `"`, double quotes otherwise."""
    quote = "'" if '"' in value else '"'
    escaped = value.replace("\\", "\\\\").replace("\n", "\\n")
    escaped = escaped.replace(quote, "\\" + quote)
    return f"{quote}{escaped}{quote}"


def parse_attrs(src: str) -> dict[str, str]:
    """The `key=value` pairs of `src`, values unescaped (last repeat wins)."""
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(src):
        double, single, bare = m.group(2), m.group(3), m.group(4)
        if double is not None:
            attrs[m.group(1)] = _unescape(double)
        elif single is not None:
            attrs[m.group(1)] = _unescape(single)
        else:
            attrs[m.group(1)] = bare
    return attrs


def format_attrs(attrs: Mapping[str, str]) -> str:
    """Space-separated `key="value"` pairs, quoted and escaped."""
    return " ".join(f"{k}={_quote(v)}" for k, v in attrs.items())


# Leaf lines


def leaf_line(name: str, attrs: Mapping[str, str]) -> str:
    """`::name{...}`, or bare `::name` without attrs."""
    if not attrs:
        return f"::{name}"
    return f"::{name}{{{format_attrs(attrs)}}}"


@dataclass(frozen=True)
class ParsedLeaf:
    """One leaf line: its offset in the body and its decoded attrs."""

    offset: int
    attrs: dict[str, str]


def parse_leaf_lines(body: str, name: str) -> list[ParsedLeaf]:
    """Each line-anchored `::name{...}` (or bare `::name`) of `body`, in order.

    Anchoring on the line start also finds leaves inside a `:::row` block,
    whose children sit on lines of their own.
    """
    line_re = re.compile(
        rf"^::{re.escape(name)}(?:\{{(.*)\}})?[ \t]*\r?$", re.MULTILINE
    )
    return [
        ParsedLeaf(offset=m.start(), attrs=parse_attrs(m.group(1) or ""))
        for m in line_re.finditer(body)
    ]


# Inline entity refs

ENTITY_REF_KINDS: frozenset[str] = frozenset({"run", "network", "report"})
EntityRef = tuple[str, str]  # (kind, id) as written

_REF_BODY = r"""(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|[^}"'\n])*"""
_ENTITY_REF_RE = re.compile(
    r":(" + "|".join(sorted(ENTITY_REF_KINDS)) + r")\{(" + _REF_BODY + r")\}"
)


def entity_ref(kind: str, ref_id: str) -> str:
    return f":{kind}{{{format_attrs({'id': ref_id})}}}"


def run_ref(run_id: UUID) -> str:
    return entity_ref("run", str(run_id))


def network_ref(path: str) -> str:
    return entity_ref("network", path)


def report_ref(report_id: UUID) -> str:
    return entity_ref("report", str(report_id))


def parse_entity_ref_offsets(text: str) -> list[tuple[int, EntityRef]]:
    """Offset and (kind, id) of each entity ref in text, in order.

    Duplicates are kept. A match without a non-empty `id` stays literal.
    """
    found: list[tuple[int, EntityRef]] = []
    for m in _ENTITY_REF_RE.finditer(text):
        ref_id = parse_attrs(m[2]).get("id")
        if ref_id:
            found.append((m.start(), (m[1], ref_id)))
    return found


# Chart directive

_FRAME_ATTRS = ("title", "subtitle", "caption", "credit", "width")


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def definition_payload(
    definition: ChartDefinition, mode: Literal["json", "python"] = "json"
) -> dict[str, Any]:
    """`definition` dumped with `query`, `marks` and `style` as set."""
    payload = definition.model_dump(mode=mode)
    for name in ("query", "marks", "style"):
        value = getattr(definition, name, None)
        if value is not None and name in payload:
            payload[name] = value.model_dump(mode=mode, exclude_unset=True)
    return payload


def chart_directive(
    definition: ChartDefinition, frame: Mapping[str, str] | None = None
) -> str:
    """The canonical directive line that draws `definition` in a report.

    A directive carries the whole definition, so a report needs no stored chart.
    `networks` (`files` on a file-bound variant), `query`, `marks`, `style` and
    `echarts` are compact JSON, quoted so a path holding `}`, `,` or a quote
    survives the round trip.
    """
    attrs: dict[str, str] = {
        "source": definition.source,
        "form": definition.form,
    }
    files = getattr(definition, "files", None)
    if files:
        attrs["files"] = _json(files)
    else:
        attrs["networks"] = _json(getattr(definition, "networks", []))
    payload = definition_payload(definition)
    query = payload["query"]
    if query:
        attrs["query"] = _json(query)
    facet = getattr(definition, "facet", None)
    if facet:
        attrs["facet"] = facet
    fold = getattr(definition, "fold", None)
    if fold:
        attrs["fold"] = str(fold)
    if payload.get("marks") is not None:
        attrs["marks"] = _json(payload["marks"])
    for name in ("style", "echarts"):
        if payload.get(name):
            attrs[name] = _json(payload[name])
    for name in _FRAME_ATTRS:
        value = (frame or {}).get(name)
        if value:
            attrs[name] = value
    return leaf_line("chart", attrs)


def parse_chart_directives(body: str) -> list[ParsedLeaf]:
    """Each line-anchored `::chart{...}` directive of `body`, in order."""
    return parse_leaf_lines(body, "chart")


def directive_networks(attrs: Mapping[str, str]) -> list[str]:
    """The network paths a directive names, `[]` for missing or malformed JSON."""
    try:
        value = json.loads(attrs.get("networks", ""))
    except ValueError:
        return []
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        return []
    return list(value)


_DEFINITION_ADAPTER: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)


def _json_attr(attrs: Mapping[str, str], name: str) -> Any:
    try:
        return json.loads(attrs[name])
    except ValueError as e:
        msg = f"chart attribute {name} is not valid JSON: {e}"
        raise UnprocessableError(msg) from e


def definition_from_attrs(
    attrs: Mapping[str, str],
) -> tuple[ChartDefinition, dict[str, str]]:
    """The definition a `::chart` directive carries and its frame attrs.

    The inverse of `chart_directive`. Malformed JSON or an invalid definition
    raises `UnprocessableError` naming the attribute or field.
    """
    raw: dict[str, Any] = {}
    for name in ("source", "form", "facet"):
        if name in attrs:
            raw[name] = attrs[name]
    for name in ("networks", "files", "query", "marks", "style", "echarts"):
        if name in attrs:
            raw[name] = _json_attr(attrs, name)
    if "fold" in attrs:
        try:
            raw["fold"] = int(attrs["fold"])
        except ValueError as e:
            msg = f"chart attribute fold is not an integer: {attrs['fold']!r}"
            raise UnprocessableError(msg) from e
    try:
        definition = _DEFINITION_ADAPTER.validate_python(raw)
    except ValidationError as err:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in err.errors()
        )
        msg = f"invalid chart definition: {detail}"
        raise UnprocessableError(msg) from err
    frame = {n: attrs[n] for n in _FRAME_ATTRS if attrs.get(n)}
    return definition, frame
