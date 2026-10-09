"""The one owner of snakemake CLI semantics: parse, merge and render the
sticky last-flag-wins flag family, and refuse the deny-listed flags."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# Each of these is argparse nargs="+" with a per-key dict update, so the last
# value for a key wins across repeated occurrences.
STICKY_FLAGS: tuple[str, ...] = (
    "--set-resources",
    "--set-threads",
    "--set-scatter",
    "--set-resource-scopes",
    "--config",
)
DENIED_FLAGS: tuple[str, ...] = ("--delete-all-output", "--unlock")

_ALIASES = {"-C": "--config"}


class SnakemakeArgsError(ValueError):
    """A snakemake argument list this module refuses; `flag` names the culprit."""

    def __init__(self, flag: str, message: str) -> None:
        super().__init__(message)
        self.flag = flag


class DeniedFlagError(SnakemakeArgsError):
    """A deny-listed flag appeared before `--`."""

    def __init__(self, flag: str, token: str | None = None) -> None:
        shown = flag if token in (None, flag) else f"{token} (resolves to {flag})"
        super().__init__(flag, f"snakemake flag {shown} is not allowed")


@dataclass(frozen=True)
class SnakemakeArgs:
    """Sticky families as `flag -> key -> value`, the opaque tail in order,
    and whatever followed `--`."""

    sticky: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    tail: tuple[str, ...] = ()
    positionals: tuple[str, ...] = ()


def _match(token: str, names: Sequence[str]) -> tuple[str, str | None] | None:
    """Return `(name, inline_value)` when `token` is exactly a name or `name=value`."""
    for name in names:
        if token == name:
            return name, None
        if token.startswith(name + "="):
            return name, token[len(name) + 1 :]
    return None


def _denied(arg: str) -> str | None:
    """Return the denied flag `arg` is, or abbreviates (argparse accepts any
    unique long-option prefix), with or without an `=value` suffix."""
    if not arg.startswith("--") or arg == "--":
        return None
    head = arg.split("=", 1)[0]
    if head == "--":
        return None
    for flag in DENIED_FLAGS:
        if flag.startswith(head):
            return flag
    return None


def _split(flag: str, value: str) -> tuple[str, str]:
    key, sep, val = value.partition("=")
    if not sep:
        raise SnakemakeArgsError(flag, f"{flag} value {value!r} is not key=value")
    return key, val


def parse(args: Sequence[str] | None) -> SnakemakeArgs:
    """Split an argv fragment into sticky families, opaque tail and positionals."""
    tokens = list(args or ())
    sticky: dict[str, dict[str, str]] = {}
    tail: list[str] = []
    positionals: tuple[str, ...] = ()
    names = (*STICKY_FLAGS, *_ALIASES)
    i = 0
    while i < len(tokens):
        arg = tokens[i]
        i += 1
        if arg == "--":
            positionals = tuple(tokens[i:])
            break
        denied = _denied(arg)
        if denied:
            raise DeniedFlagError(denied, arg)
        if arg.startswith("-C") and arg != "-C" and not arg.startswith("-C="):
            # argparse's attached short form, `-Ck=v` is `--config k=v`.
            hit: tuple[str, str | None] | None = ("-C", arg[2:])
        else:
            hit = _match(arg, names)
        if hit is None:
            tail.append(arg)
            continue
        name, inline = hit
        flag = _ALIASES.get(name, name)
        if inline is not None:
            values = [inline]
        else:
            values = []
            while i < len(tokens) and not tokens[i].startswith("-"):
                values.append(tokens[i])
                i += 1
        if not values:
            raise SnakemakeArgsError(flag, f"{flag} needs at least one key=value")
        family = sticky.setdefault(flag, {})
        for value in values:
            key, val = _split(flag, value)
            family[key] = val
    return SnakemakeArgs(sticky=sticky, tail=tuple(tail), positionals=positionals)


def merge(*layers: SnakemakeArgs) -> SnakemakeArgs:
    """Fold layers, least specific first: later keys replace earlier ones,
    tails and positionals concatenate."""
    sticky: dict[str, dict[str, str]] = {}
    tail: list[str] = []
    positionals: list[str] = []
    for layer in layers:
        for flag, family in layer.sticky.items():
            sticky.setdefault(flag, {}).update(family)
        tail.extend(layer.tail)
        positionals.extend(layer.positionals)
    return SnakemakeArgs(
        sticky=sticky, tail=tuple(tail), positionals=tuple(positionals)
    )


def render(args: SnakemakeArgs) -> list[str]:
    """Emit the tail, then one flag per non-empty family, then `--` positionals.

    Families follow the tail so an nargs="+" flag never swallows a bare target.
    """
    out = list(args.tail)
    for flag in STICKY_FLAGS:
        family = args.sticky.get(flag)
        if family:
            out.append(flag)
            out.extend(f"{k}={v}" for k, v in family.items())
    if args.positionals:
        out.extend(("--", *args.positionals))
    return out
