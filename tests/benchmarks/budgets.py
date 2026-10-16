"""Per-case p95 budgets in seconds, keyed by case id (`<area>.<what>.<scale|small>`).

A case absent here is measured and reported but never fails.

Rule: `max(0.02, 3 x p95)` rounded up to two significant figures, p95 being the
higher of two full `make bench` passes on an Apple M1 Pro. The 3 covers slower CI cores.
"""

from __future__ import annotations

BUDGETS: dict[str, float] = {
    # Opening a record (tests/benchmarks/test_record_open.py)
    "open.open_record.scale": 0.027,
    "open.open_record.small": 0.023,
    "open.record_sql.warm.scale": 0.56,
    "open.record_sql.warm.small": 0.13,
    "open.record_sql.cold.scale": 2.2,
    "open.record_sql.cold.small": 0.82,
    "open.first_views.scale": 2.4,
    "open.first_views.small": 0.48,
    # POST /statistics through the ASGI app (test_statistics_route.py)
    "route.statistics.1.scale": 26,
    "route.statistics.1.small": 9,
    "route.statistics.8.scale": 110,
    "route.statistics.8.small": 27,
    # Chart renders, one case per BENCH_CASES entry (test_chart_render.py)
    "render.statistics_bar.scale": 3.7,
    "render.statistics_stacked_bar.scale": 3.5,
    "render.statistics_line.scale": 8.6,
    "render.statistics_area.scale": 8,
    "render.duration_curve.scale": 16,
    "render.heatmap.scale": 8.8,
    "render.attribute_members.scale": 0.83,
    "render.attribute_time.scale": 8.7,
    "render.sankey.scale": 35,
    "render.cost_treemap.scale": 16,
    "render.capacity_map.scale": 2.1,
    "render.conversion_graph.scale": 2.6,
    "render.statistics_bar.small": 0.98,
    "render.statistics_stacked_bar.small": 1.1,
    "render.statistics_line.small": 1.9,
    "render.statistics_area.small": 1.9,
    "render.duration_curve.small": 1.8,
    "render.heatmap.small": 1.9,
    "render.attribute_members.small": 0.23,
    "render.attribute_time.small": 0.31,
    "render.sankey.small": 2.9,
    "render.cost_treemap.small": 4.2,
    "render.capacity_map.small": 0.83,
    "render.conversion_graph.small": 0.79,
    # Multi-network renders and bare compute_statistics, 1 to 8 networks
    "multi.statistics_bar.1.scale": 2,
    "multi.statistics_bar.2.scale": 3.9,
    "multi.statistics_bar.4.scale": 7.9,
    "multi.statistics_bar.8.scale": 41,
    "multi.statistics_bar.1.small": 1.5,
    "multi.statistics_bar.2.small": 3.2,
    "multi.statistics_bar.4.small": 8.9,
    "multi.statistics_bar.8.small": 22,
    "multi.facet_network.2.scale": 3.9,
    "multi.facet_network.4.scale": 7.9,
    "multi.facet_network.8.scale": 41,
    "multi.facet_network.2.small": 3.2,
    "multi.facet_network.4.small": 8.9,
    "multi.facet_network.8.small": 22,
    "multi.compute.1.scale": 1.9,
    "multi.compute.2.scale": 15,
    "multi.compute.4.scale": 22,
    "multi.compute.8.scale": 18,
    "multi.compute.1.small": 0.94,
    "multi.compute.2.small": 4.5,
    "multi.compute.4.small": 3,
    "multi.compute.8.small": 5.9,
    # Chart LRU hits
    "cache.hit.scale": 0.02,
    "cache.hit.small": 0.02,
    # Network export (test_export.py)
    "export.nc.scale": 2500,
    "export.nc.small": 7.4,
}
