"""Per-case p95 budgets in seconds, keyed by case id (`<area>.<what>.<scale|small>`).

A case absent here is measured and reported but never fails.
"""

from __future__ import annotations

BUDGETS: dict[str, float] = {}
