"""The config-semantics check: what pypsa-eur's config schema cannot say
about an `adjustments` or cost-overwrite change, so a run never silently
ignores it.

pypsa-eur reads `adjustments.<electricity|sector>.<factor|absolute>` as
`{Component: {carrier: {attribute: value}}}` (scripts/prepare_network.py:
modify_attribute) and skips, without a log line, a carrier no component
carries; its schema admits any three-deep mapping, so carrier and attribute
swapped (`Generator.capital_cost.solar`) pass validation and change
nothing. `costs.overwrites.<parameter>.<technology>` takes absolute numbers
for the raw cost-table attributes only (scripts/process_cost_data.py): the
prepared `capital_cost` and `marginal_cost` entries under it are clobbered
by the empty `costs.capital_cost` and `costs.marginal_cost` defaults, and
`solar`'s capital cost is copied from `solar-utility` after the raw
overwrites apply. Each rule here names one of those traps. The tables are
static on purpose: this check runs on every bundle write, and importing
pypsa for its component attributes costs seconds.

Pure: the model name, the effective config changes and the model's default
config in, a verdict out. Only pypsa-eur carries these rules; another model
is a skip.
"""

from collections.abc import Iterable
from typing import Any

from pypsa_app.backend.referee.bundle import ConfigChange, ModelName
from pypsa_app.backend.referee.verdict import Verdict

Leaf = tuple[str, Any]

ADJUSTMENTS_KEY = "adjustments"
ADJUSTMENT_BLOCKS = ("electricity", "sector")
ADJUSTMENT_MODES = ("factor", "absolute")

# PyPSA components pypsa-eur's adjustments may name, with the static
# attributes an adjustment can scale or set on each.
_COMMON_NOM = ("capital_cost", "marginal_cost", "lifetime", "build_year")
STATIC_ATTRS: dict[str, frozenset[str]] = {
    "Generator": frozenset(
        (
            *_COMMON_NOM,
            "p_nom",
            "p_nom_min",
            "p_nom_max",
            "p_nom_extendable",
            "p_min_pu",
            "p_max_pu",
            "efficiency",
            "ramp_limit_up",
            "ramp_limit_down",
            "start_up_cost",
            "shut_down_cost",
            "min_up_time",
            "min_down_time",
            "e_sum_min",
            "e_sum_max",
        )
    ),
    "Link": frozenset(
        (
            *_COMMON_NOM,
            "p_nom",
            "p_nom_min",
            "p_nom_max",
            "p_nom_extendable",
            "p_min_pu",
            "p_max_pu",
            "efficiency",
            "efficiency2",
            "efficiency3",
            "efficiency4",
            "length",
            "ramp_limit_up",
            "ramp_limit_down",
        )
    ),
    "Store": frozenset(
        (
            *_COMMON_NOM,
            "e_nom",
            "e_nom_min",
            "e_nom_max",
            "e_nom_extendable",
            "e_min_pu",
            "e_max_pu",
            "e_initial",
            "e_cyclic",
            "standing_loss",
        )
    ),
    "StorageUnit": frozenset(
        (
            *_COMMON_NOM,
            "p_nom",
            "p_nom_min",
            "p_nom_max",
            "p_nom_extendable",
            "p_min_pu",
            "p_max_pu",
            "efficiency_store",
            "efficiency_dispatch",
            "max_hours",
            "standing_loss",
            "inflow",
            "cyclic_state_of_charge",
        )
    ),
    "Line": frozenset(
        (
            *_COMMON_NOM,
            "s_nom",
            "s_nom_min",
            "s_nom_max",
            "s_nom_extendable",
            "s_max_pu",
            "length",
            "r",
            "x",
        )
    ),
    "Transformer": frozenset(
        (
            *_COMMON_NOM,
            "s_nom",
            "s_nom_min",
            "s_nom_max",
            "s_nom_extendable",
            "s_max_pu",
        )
    ),
    "Load": frozenset(("p_set", "sign")),
    "Bus": frozenset(("v_nom", "x", "y")),
}
_ANY_ATTR: frozenset[str] = frozenset().union(*STATIC_ATTRS.values())

# The hydro sub-carriers attach_hydro adds beside the config's carrier lists.
_IMPLICIT_CARRIERS: frozenset[str] = frozenset(("hydro", "ror", "PHS"))
_CARRIER_LIST_KEYS = (
    "electricity.renewable_carriers",
    "electricity.conventional_carriers",
    "electricity.extendable_carriers.Generator",
)

COSTS_KEY = "costs"
OVERWRITES_KEY = "overwrites"
# The raw cost-table attributes `costs.overwrites` may set
# (scripts/process_cost_data.py's overwrite loop).
OVERWRITE_PARAMS: frozenset[str] = frozenset(
    ("investment", "lifetime", "FOM", "VOM", "efficiency", "fuel", "standing losses")
)
# Prepared attributes that `costs.overwrites` carries only nominally:
# process_cost_data copies `costs.<attr>` over `costs.overwrites.<attr>`.
CLOBBERED_PARAMS: frozenset[str] = frozenset(("capital_cost", "marginal_cost"))
# A technology whose raw cost row is read from another's after the raw
# overwrites apply.
ALIASED_TECHS: dict[str, str] = {"solar": "solar-utility"}

_NESTING = (
    "adjustments.<electricity|sector>.<factor|absolute>"
    ".<Component>.<carrier>.<attribute>"
)
# Segments of a leaf: adjustments, block, mode, then component, carrier, attribute.
_ADJ_HEAD = 3
_ADJ_TAIL = 3
# Segments after `overwrites`: parameter, technology.
_OVERWRITE_TAIL = 2
# `costs.<capital_cost|marginal_cost>.<technology>`.
_PREPARED_LEAF = 3


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_year_mapping(value: Any) -> bool:
    """A `{year: number}` leaf: every key int-like, every value a number."""
    if not isinstance(value, dict) or not value:
        return False
    return all(
        (isinstance(k, int) or (isinstance(k, str) and k.isdigit())) and _is_number(v)
        for k, v in value.items()
    )


def flatten_leaves(key: str, value: Any) -> list[Leaf]:
    """A change's fully qualified leaves: the dotted key extended by every
    nested mapping key, down to a scalar, a list or a `{year: number}`
    mapping. A change written as a leaf key and one written as a mapping
    under a parent key flatten to the same leaves."""
    if isinstance(value, dict) and value and not _is_year_mapping(value):
        leaves: list[Leaf] = []
        for sub, inner in value.items():
            leaves.extend(flatten_leaves(f"{key}.{sub}", inner))
        return leaves
    return [(key, value)]


def _known_carriers(
    default_cfg: dict[str, Any] | None, changes: Iterable[tuple[str, ConfigChange]]
) -> frozenset[str]:
    """The generator carriers the folded config enables: the default's three
    carrier lists overlaid with any bundle change to them, plus the hydro
    sub-carriers; empty when the default config is unavailable."""
    lists: dict[str, Any] = {}
    if default_cfg is not None:
        for dotted in _CARRIER_LIST_KEYS:
            node: Any = default_cfg
            for part in dotted.split("."):
                node = node.get(part) if isinstance(node, dict) else None
            lists[dotted] = node
    for _addr, change in changes:
        key, value = change.payload.key, change.payload.value
        if key in _CARRIER_LIST_KEYS:
            lists[key] = value
        elif key == "electricity.extendable_carriers" and isinstance(value, dict):
            lists["electricity.extendable_carriers.Generator"] = value.get("Generator")
    carriers: set[str] = set()
    for value in lists.values():
        if isinstance(value, list):
            carriers.update(str(c) for c in value)
    return frozenset(carriers) | _IMPLICIT_CARRIERS if carriers else frozenset()


def _adjustment_shape_error(leaf: str, value: Any) -> str | None:
    """Why a leaf is not `Component.carrier.attribute` under a block and
    mode, or None when it is (or is a whole-block bool that needs no check)."""
    parts = leaf.split(".")
    if len(parts) <= _ADJ_HEAD:
        # adjustments.<block>.<mode> set to a bool as a whole is nothing to check.
        if isinstance(value, bool) or value is None or value == {}:
            return None
        return f"'{leaf}' stops short of a component, carrier and attribute"
    block, mode = parts[1], parts[2]
    rest = parts[_ADJ_HEAD:]
    if block not in ADJUSTMENT_BLOCKS or mode not in ADJUSTMENT_MODES:
        return f"'{leaf}' is not under an adjustments block and mode"
    if len(rest) != _ADJ_TAIL:
        return (
            f"'{leaf}' has {len(rest)} segment(s) after '{mode}' where exactly "
            "three are needed"
        )
    return _adjustment_attr_error(leaf, block, mode, *rest)


def _adjustment_attr_error(
    leaf: str, block: str, mode: str, component: str, carrier: str, attribute: str
) -> str | None:
    attrs = STATIC_ATTRS.get(component)
    if attrs is None:
        return f"'{component}' is not a PyPSA component ({', '.join(STATIC_ATTRS)})"
    if attribute in attrs:
        return None
    if carrier in _ANY_ATTR:
        return (
            f"'{leaf}' has carrier and attribute swapped: '{carrier}' is a "
            f"{component} attribute and '{attribute}' is not, e.g. "
            f"adjustments.{block}.{mode}.{component}.{attribute}.{carrier}; "
            f"pypsa-eur matches no component with carrier '{carrier}' and skips "
            "the change without a word"
        )
    return f"'{attribute}' is not a static attribute of {component}"


def _check_adjustment_leaf(
    addr: str, leaf: str, value: Any, carriers: frozenset[str], verdict: Verdict
) -> None:
    error = _adjustment_shape_error(leaf, value)
    if error is not None:
        verdict.fail("adjustment-shape", f"{addr}: {error} -- the shape is {_NESTING}")
        return
    parts = leaf.split(".")
    if len(parts) <= _ADJ_HEAD:
        return
    mode, component, carrier, attribute = parts[2], *parts[_ADJ_HEAD:]
    if not (_is_number(value) or _is_year_mapping(value)):
        verdict.fail(
            "adjustment-value",
            f"{addr}: '{leaf}' is {value!r}; a {mode} is a number, or a "
            "{year: number} mapping over the planning horizons",
        )
        return
    verdict.ok("adjustment-shape", f"{addr}: '{leaf}' names {component}.{attribute}")
    if component == "Generator" and carriers and carrier not in carriers:
        verdict.warn(
            "adjustment-carrier",
            f"{addr}: no generator carrier '{carrier}' in the config's carrier "
            "lists (renewable, conventional, extendable) -- the change may "
            "match nothing",
        )


def _overwrite_error(leaf: str, value: Any) -> tuple[str, str] | None:
    """The (code, message) refusing a `costs.overwrites` leaf, or None."""
    rest = leaf.split(".")[2:]
    if not rest:
        if value in ({}, None):
            return None
        return (
            "cost-overwrite-shape",
            f"'{leaf}' is costs.overwrites.<parameter>.<technology>",
        )
    if len(rest) != _OVERWRITE_TAIL:
        return (
            "cost-overwrite-shape",
            (
                f"'{leaf}' has {len(rest)} segment(s) after 'overwrites' where "
                "costs.overwrites.<parameter>.<technology> needs two"
            ),
        )
    return _overwrite_param_error(leaf, rest[0], rest[1], value)


def _overwrite_param_error(
    leaf: str, param: str, tech: str, value: Any
) -> tuple[str, str] | None:
    if param in CLOBBERED_PARAMS:
        return (
            "cost-overwrite-clobbered",
            (
                f"'{leaf}' is overwritten by the empty costs.{param} default "
                f"before it applies -- write costs.{param}.{tech} instead"
            ),
        )
    if param not in OVERWRITE_PARAMS:
        return (
            "cost-overwrite-param",
            (
                f"'{param}' is not a raw cost-table attribute "
                f"({', '.join(sorted(OVERWRITE_PARAMS))}); a prepared cost goes "
                "under costs.capital_cost or costs.marginal_cost"
            ),
        )
    if not _is_number(value):
        return ("cost-overwrite-value", _value_message(leaf, value))
    return None


def _value_message(leaf: str, value: Any) -> str:
    return (
        f"'{leaf}' is {value!r}; a cost overwrite is an absolute number in the "
        "cost table's unit -- a relative change is "
        "adjustments.<electricity|sector>.factor.<Component>.<carrier>.<attribute>"
    )


def _check_cost_leaf(addr: str, leaf: str, value: Any, verdict: Verdict) -> None:
    parts = leaf.split(".")
    if len(parts) < _OVERWRITE_TAIL:
        return
    block = parts[1]
    if block == OVERWRITES_KEY:
        error = _overwrite_error(leaf, value)
        if error is not None:
            verdict.fail(error[0], f"{addr}: {error[1]}")
            return
        if len(parts) <= _OVERWRITE_TAIL:
            return
        param, tech = parts[2], parts[3]
        verdict.ok("cost-overwrite", f"{addr}: '{leaf}' sets {param} of {tech}")
        if tech in ALIASED_TECHS:
            verdict.warn(
                "cost-overwrite-alias",
                f"{addr}: pypsa-eur reads '{tech}' costs from "
                f"'{ALIASED_TECHS[tech]}' after the raw overwrites apply -- "
                f"target '{ALIASED_TECHS[tech]}' instead",
            )
    elif block in CLOBBERED_PARAMS and len(parts) == _PREPARED_LEAF:
        if _is_number(value):
            verdict.ok("cost-overwrite", f"{addr}: '{leaf}' sets {block} of {parts[2]}")
        else:
            verdict.fail(
                "cost-overwrite-value", f"{addr}: {_value_message(leaf, value)}"
            )


def check_config_semantics(
    model: ModelName,
    changes: list[tuple[str, ConfigChange]],
    default_cfg: dict[str, Any] | None,
) -> Verdict:
    """Hold every `adjustments.*` and `costs.*` config change to the shapes
    pypsa-eur actually reads. Pure: model, changes and default config in,
    verdict out."""
    verdict = Verdict(checker="config-semantics")
    if model != "pypsa-eur":
        verdict.skip("semantics-skip", f"no adjustment or cost rules for {model}")
        return verdict
    carriers = _known_carriers(default_cfg, changes)
    for addr, change in changes:
        key = change.payload.key
        head = key.split(".", 1)[0]
        if head not in (ADJUSTMENTS_KEY, COSTS_KEY):
            continue
        for leaf, value in flatten_leaves(key, change.payload.value):
            if head == ADJUSTMENTS_KEY:
                _check_adjustment_leaf(addr, leaf, value, carriers, verdict)
            else:
                _check_cost_leaf(addr, leaf, value, verdict)
    return verdict
