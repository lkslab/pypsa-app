"""Process-wide singletons as explicit holders, built on first use.

A leaf module: it imports nothing from the app, so any layer may hold one.
"""

from collections.abc import Callable
from typing import Any

_holders: list["Holder[Any]"] = []


class Holder[T]:
    """One lazily built process-wide value that tests can install or reset."""

    def __init__(
        self,
        build: Callable[[], T],
        *,
        on_reset: Callable[[T], None] | None = None,
    ) -> None:
        self._build = build
        self._on_reset = on_reset
        self._value: T | None = None
        self._built = False
        _holders.append(self)

    def current(self) -> T:
        """The held value, built on first use."""
        if not self._built:
            self._value = self._build()
            self._built = True
        return self._value  # type: ignore[return-value]

    def install(self, value: T) -> None:
        """Replace the held value."""
        self._value = value
        self._built = True

    def reset(self) -> None:
        """Run ``on_reset`` on a built value, then forget it."""
        if self._built and self._on_reset is not None:
            self._on_reset(self._value)  # type: ignore[arg-type]
        self._value = None
        self._built = False


def reset() -> None:
    """Reset every holder, in construction order."""
    for holder in _holders:
        holder.reset()
