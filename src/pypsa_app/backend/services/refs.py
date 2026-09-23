"""Inline reference directives: `:run{id="..."}`-shaped text the frontend's
inline-directive parser turns into a chip, distinct from the block `::plot{...}`
directive family in `services/plots/service.py`. A uuid needs no escaping, so
each helper is a one-line format, not a route change - response models expose
the result through a `ref` computed field instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from uuid import UUID


def run_ref(run_id: UUID) -> str:
    return f':run{{id="{run_id}"}}'


def network_ref(network_id: UUID) -> str:
    return f':network{{id="{network_id}"}}'


def report_ref(report_id: UUID) -> str:
    return f':report{{id="{report_id}"}}'
