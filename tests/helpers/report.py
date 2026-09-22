"""Build a report.md fixture against the TODO-line contract, not an anchor.

Every slot's identity while unfilled is its own `*TODO (<slot-id>): ...*`
line. Filling a slot means deleting that line and splicing content in its
place.
"""

from __future__ import annotations

import re

_TODO_LINE_RE_TEMPLATE = r"^\*TODO \({slot_id}\): .*\*$"


def fill_todo(text: str, slot_id: str, replacement: str) -> str:
    """Delete slot_id's TODO line, splicing replacement in its place."""
    pattern = re.compile(
        _TODO_LINE_RE_TEMPLATE.format(slot_id=re.escape(slot_id)), re.MULTILINE
    )
    new_text, n = pattern.subn(lambda _m: replacement, text, count=1)
    assert n == 1, f"no TODO line for slot {slot_id!r}"
    return new_text


def filled_bullets(n: int, prefix: str) -> str:
    """n bullet lines, e.g. `- problem agreement 0`, `- problem agreement 1`."""
    return "\n".join(f"- {prefix} agreement {i}" for i in range(n))


def plot_directive(name: str) -> str:
    """A `::plot{...}` directive line, the deterministic figure syntax."""
    return f'::plot{{src="{name}"}}'


def figure_directive(name: str) -> str:
    """A `::figure{...}` directive line, the custom-figure-bundle syntax."""
    return f'::figure{{id="{name}"}}'
