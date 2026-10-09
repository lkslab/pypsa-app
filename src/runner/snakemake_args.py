"""The one owner of snakemake CLI semantics: parse, merge and render the
sticky last-flag-wins flag family, refuse the denied flags everywhere and the
app-owned reserved flags at the client boundary."""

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
# Destructive or state-faking: refused by `parse`, so everywhere.
DENIED_FLAGS: tuple[str, ...] = (
    "--delete-all-output",
    "--delete-temp-output",
    "--unlock",
    "--cleanup-metadata",
    "--cleanup-shadow",
    "--touch",
    "--dry-run",
    "--directory",
)
# Composed by the app or the backend: refused only in client args.
RESERVED_FLAGS: tuple[str, ...] = (
    "--profile",
    "--workflow-profile",
    "--executor",
    "--configfile",
    "--logger",
)
_OWNERS = {
    "--profile": "set by the compute backend",
    "--workflow-profile": "set by the compute backend",
    "--executor": "set by the compute backend",
    "--configfile": "set by the run request",
    "--logger": "owned by the runner",
}

# Spelling -> canonical flag, measured against snakemake 9.27's argparse.
_ALIASES = {
    "-C": "--config",
    "--dryrun": "--dry-run",
    "-n": "--dry-run",
    "-t": "--touch",
    "-d": "--directory",
    "--cm": "--cleanup-metadata",
    "-e": "--executor",
    "--configfiles": "--configfile",
}
_SPELLINGS = {
    **{f: f for f in (*STICKY_FLAGS, *DENIED_FLAGS, *RESERVED_FLAGS)},
    **_ALIASES,
}
_STICKY_SPELLINGS = tuple(s for s, f in _SPELLINGS.items() if f in STICKY_FLAGS)
_LONG_SPELLINGS = tuple(s for s in _SPELLINGS if s.startswith("--"))
# Snakemake's zero-argument short options, which argparse lets a cluster chain.
_SHORT_SWITCHES = frozenset("hntkfFlSDvpa")


class SnakemakeArgsError(ValueError):
    """A snakemake argument list this module refuses; `flag` names the culprit."""

    def __init__(self, flag: str, message: str) -> None:
        super().__init__(message)
        self.flag = flag


def _shown(flag: str, token: str | None) -> str:
    return flag if token in (None, flag) else f"{token} (resolves to {flag})"


class DeniedFlagError(SnakemakeArgsError):
    """A denied flag appeared before `--`."""

    def __init__(self, flag: str, token: str | None = None) -> None:
        super().__init__(flag, f"snakemake flag {_shown(flag, token)} is not allowed")


class ReservedFlagError(SnakemakeArgsError):
    """A reserved flag appeared before `--` in client args; `owner` says who sets it."""

    def __init__(self, flag: str, token: str | None = None) -> None:
        self.owner = _OWNERS[flag]
        super().__init__(flag, f"snakemake flag {_shown(flag, token)} is {self.owner}")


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


def _resolve(token: str) -> tuple[str, ...]:
    """Return the canonical flags `token` may name.

    A long token (`=value` dropped) that is exactly a known spelling names only
    that flag, so `--config` never reads as `--configfile`; otherwise it names
    every flag it abbreviates (argparse takes any unique prefix). A short
    cluster names each listed alias up to its first value-taking or unknown
    character, so `-pn` names `--dry-run` while `-c4` names nothing.
    """
    if token.startswith("--"):
        head = token.split("=", 1)[0]
        if head == "--":
            return ()
        if head in _SPELLINGS:
            return (_SPELLINGS[head],)
        return tuple(
            dict.fromkeys(_SPELLINGS[s] for s in _LONG_SPELLINGS if s.startswith(head))
        )
    if not token.startswith("-"):
        return ()
    flags = []
    for char in token[1:]:
        if f"-{char}" in _ALIASES:
            flags.append(_ALIASES[f"-{char}"])
        if char not in _SHORT_SWITCHES:
            break
    return tuple(flags)


def _listed(token: str, tier: Sequence[str]) -> str | None:
    """Return the first flag of `tier` that `token` may name."""
    named = _resolve(token)
    return next((flag for flag in tier if flag in named), None)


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
    i = 0
    while i < len(tokens):
        arg = tokens[i]
        i += 1
        if arg == "--":
            positionals = tuple(tokens[i:])
            break
        denied = _listed(arg, DENIED_FLAGS)
        if denied:
            raise DeniedFlagError(denied, arg)
        if arg.startswith("-C") and arg != "-C" and not arg.startswith("-C="):
            # argparse's attached short form, `-Ck=v` is `--config k=v`.
            hit: tuple[str, str | None] | None = ("-C", arg[2:])
        else:
            hit = _match(arg, _STICKY_SPELLINGS)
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


def parse_client_args(args: Sequence[str] | None) -> SnakemakeArgs:
    """Parse args a client (a run request or the assistant) passed, also
    refusing the reserved flags the app or backend composes itself."""
    parsed = parse(args)
    for arg in args or ():
        if arg == "--":
            break
        reserved = _listed(arg, RESERVED_FLAGS)
        if reserved:
            raise ReservedFlagError(reserved, arg)
    return parsed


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
