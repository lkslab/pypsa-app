"""Git hardening for every git call that touches a workdir.

A workdir's own `.git/` config must never run code on the host, so fsmonitor
and hooks are forced off. The empty `credential.helper` resets the helper
list, so a 401 fails with git's own message instead of hanging in a host
helper. `hardened_env` is the form for a local subprocess, `hardened_prefix`
the form for a command string handed to a `Transport`.
"""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

GIT_HARDENING: tuple[tuple[str, str], ...] = (
    ("core.fsmonitor", "false"),
    ("core.hooksPath", "/dev/null"),
    ("credential.helper", ""),
)


def hardened_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy `env` with the hardening appended after its own `GIT_CONFIG_*` entries.

    The caller's entries survive and the hardening, coming last, wins.
    """
    out = dict(env or {})
    count = int(out.get("GIT_CONFIG_COUNT", "0"))
    for offset, (key, value) in enumerate(GIT_HARDENING):
        out[f"GIT_CONFIG_KEY_{count + offset}"] = key
        out[f"GIT_CONFIG_VALUE_{count + offset}"] = value
    out["GIT_CONFIG_COUNT"] = str(count + len(GIT_HARDENING))
    return out


def hardened_prefix() -> str:
    """The hardening as a shell-quoted `KEY=VALUE` prefix for a command string."""
    env = hardened_env()
    count = env.pop("GIT_CONFIG_COUNT")
    pairs = [("GIT_CONFIG_COUNT", count), *env.items()]
    return " ".join(f"{name}={shlex.quote(value)}" for name, value in pairs)
