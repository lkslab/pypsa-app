"""Builders for inline reference directives like `:run{id="..."}`, distinct
from the block `::plot{...}` directives in `services/plots/service.py`.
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
