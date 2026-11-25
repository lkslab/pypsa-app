"""Per-case p95 budgets in seconds, keyed by case id (`<area>.<what>.<scale|small>`).

A case absent here is measured and reported but never fails.

Rule: `max(0.02, 3 x p95)` rounded up to two significant figures, p95 being the
higher of two full `make bench` passes on an Apple M1 Pro (the open cases: two
runs, the higher p95). The factor of 3 covers the CI runner's slower cores and
the run-to-run noise at 3 to 5 samples, where p95 is the maximum. A case without
a budget is measured and cannot fail.

The open cases measure the record cache in `src/recordstats/cache.py`. Its key
is the record path plus the manifest's mtime. It shares one `RecordViews` per
record and hands every `open_record` caller its own DuckDB cursor. The static
and output views are built on first use. It is an LRU of `record_cache_size`
records, and an entry evicted while held is closed by its last release. The
chart LRU answers before any open, so the record cache serves misses,
non-chart statistics and the map.
"""

from __future__ import annotations

BUDGETS: dict[str, float] = {
    # Opening a record (tests/benchmarks/test_record_open.py)
    "open.miss.scale": 0.030,
    "open.miss.small": 0.024,
    "open.hit.scale": 0.02,
    "open.hit.small": 0.02,
    "open.first_views.scale": 0.67,
    "open.first_views.small": 0.23,
    # Map services (tests/benchmarks/test_map.py)
    "map.geo.scale": 0.64,
    "map.geo.small": 0.25,
    "map.values.static.scale": 0.39,
    "map.values.static.small": 0.16,
    "map.values.stepped.scale": 88,
    "map.values.stepped.small": 0.26,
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
    # Dispatch bounds are unmeasured, set at 2x the slowest statistics render.
    "render.dispatch_storage.scale": 32,
    "render.dispatch_generator.scale": 32,
    "render.dispatch_storage.small": 3.8,
    "render.dispatch_generator.small": 3.8,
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
