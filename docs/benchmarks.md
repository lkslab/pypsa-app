# Read-path benchmarks

Timed cases over the record read path: opening a record, rendering charts and
statistics, and netCDF export. They live in
`tests/benchmarks`, carry the `benchmark` marker, and are excluded from plain
`pytest` runs and from `make check`. This page holds what each case measures,
the host the baseline was taken on, the baseline itself, the budget rule, what
the numbers say, and the record cache as built.

## 1. What the cases measure and how to run them

Every case runs against two records: `scale`, the 8760-snapshot full-year
hourly network (built into `.pytest_cache/d/statistics-scale` on first use,
which takes minutes), and `small`, `tests/fixtures/networks/eur_mini.nc`. A
case id is `<area>.<what>.<scale|small>`. Each case does one untimed warmup
call, then times `repeat` calls (20 for the open cases and, at `small`, the
renders and routes; 5 at `scale` for renders and routes; 3 at `scale` and 10 at
`small` for export; 50 for cache hits). With fewer than 20 samples the p95 is
the maximum.

| ids | measures |
|---|---|
| `open.miss.*` | `open_record(path)` entered and left with the record cache cleared before each call: a cold open that builds `RecordViews` and closes it again |
| `open.hit.*` | the same on a warm cache: a cursor off the shared views |
| `open.first_views.*` | a cold `open_record` plus a count over the first static view and the first output view, the first work any statistic does (it builds those views lazily) |
| `map.geo.*` | `network_map(path, None)`: the geo response of a warm record |
| `map.values.static.*` | `network_source_values` for `s:optimal_capacity` on the `bus` target, no step |
| `map.values.stepped.*` | the same for `s:energy_balance` with `step="W"` |
| `render.<case>.*` | one `render_cached` miss per `BENCH_CASES` entry (`tests/benchmarks/chart_cases.py`: every chart source and form but the attribute heatmap), chart LRU cleared before each call |
| `multi.statistics_bar.<k>.*` | the `statistics_bar` render over k networks (k = 1, 2, 4, 8), LRU cleared each call |
| `multi.facet_network.<k>.*` | the same query as a `stacked_bar` with `facet="network"` over k networks (k = 2, 4, 8; one network has nothing to facet by), LRU cleared each call; same budget as `multi.statistics_bar.<k>.*`, being the same compute plus a compiler pass |
| `multi.compute.<k>.*` | `compute_statistics` alone on the same query, no chart on top |
| `cache.hit.*` | a repeat `render_cached` served by the chart LRU |
| `export.nc.*` | `export_netcdf` of the record |

A faceted render computes statistics once for all its networks: the panels fan
out from one frame, not from one request each. A non-timed test spies
`compute_statistics` and asserts a 4-network facet calls it exactly once.

`cache.redis_hit.*` also exists but only runs when `TEST_REDIS_URL` is set, so
it has no budget. The k-network cases reuse one record path k times, so the
operating system's page cache serves every network after the first: they
measure k times the CPU work and not k times the disk reads, which is
optimistic for k distinct networks.

Run everything serially with `make bench`, which runs each module in its own
`uv run pytest -m benchmark <module> -v` process: building the scale network for
export peaks at about 46 GB and settles near 10 GB, so the `Statistics scale`
CI job runs on a 64 GB runner. The 16 GB baseline host below only gets through
it on macOS memory compression and swap, which the tiled data compresses well. Never add `-n`: parallel workers skew the timings. A full run takes 70 to 90 minutes, almost all of it export at scale.
The per-case table prints at the end of each module's run, and every run merges
its cases into `.pytest_cache/d/benchmarks/results.json`, replacing the
entries it re-measured; `make bench` clears the file first. The `Statistics scale` CI job runs the suite on pushes to main and uploads that file.

## 2. Measuring host

| | |
|---|---|
| CPU | Apple M1 Pro, 8 cores |
| RAM | 16 GiB |
| OS | macOS 26.6.2 (25G83) |
| pypsa | 0.35.1.post1.dev474+gbb55cd84d |
| datarecord | 0.0.0 (as `importlib.metadata` reports it) |

The baseline is two full passes of the suite, modules run one after the other
with nothing else heavy running on the host. Pass 1 is visibly noisier than
pass 2 on several cases (the p95 of `render.sankey.scale` is 11.6 s against
5.4 s), which is why the budget takes the higher p95 of the two.

## 3. Baseline

p50 and p95 in each pass, and the budget.

| case | p50 pass 1 | p50 pass 2 | p95 pass 1 | p95 pass 2 | budget |
|---|---:|---:|---:|---:|---:|
| `render.statistics_bar.scale` | 957.6 ms | 663.7 ms | 1.22 s | 680.7 ms | 3.7 s |
| `render.statistics_stacked_bar.scale` | 969.9 ms | 825.0 ms | 1.14 s | 839.7 ms | 3.5 s |
| `render.statistics_line.scale` | 2.55 s | 2.07 s | 2.86 s | 2.13 s | 8.6 s |
| `render.statistics_area.scale` | 2.41 s | 2.07 s | 2.64 s | 2.07 s | 8 s |
| `render.duration_curve.scale` | 3.69 s | 1.58 s | 5.04 s | 1.84 s | 16 s |
| `render.heatmap.scale` | 2.80 s | 2.07 s | 2.91 s | 2.07 s | 8.8 s |
| `render.attribute_members.scale` | 253.7 ms | 194.2 ms | 275.6 ms | 195.5 ms | 0.83 s |
| `render.attribute_time.scale` | 2.35 s | 1.93 s | 2.88 s | 1.94 s | 8.7 s |
| `render.sankey.scale` | 5.55 s | 5.39 s | 11.65 s | 5.41 s | 35 s |
| `render.cost_treemap.scale` | 4.71 s | 4.82 s | 4.73 s | 5.06 s | 16 s |
| `render.capacity_map.scale` | 652.2 ms | 673.4 ms | 654.5 ms | 679.3 ms | 2.1 s |
| `render.conversion_graph.scale` | 844.7 ms | 861.9 ms | 848.2 ms | 862.0 ms | 2.6 s |
| `render.statistics_bar.small` | 296.3 ms | 300.5 ms | 323.4 ms | 302.6 ms | 0.98 s |
| `render.statistics_stacked_bar.small` | 344.0 ms | 348.0 ms | 351.8 ms | 349.6 ms | 1.1 s |
| `render.statistics_line.small` | 594.1 ms | 602.2 ms | 607.1 ms | 605.6 ms | 1.9 s |
| `render.statistics_area.small` | 592.9 ms | 601.1 ms | 600.6 ms | 611.3 ms | 1.9 s |
| `render.duration_curve.small` | 565.8 ms | 571.7 ms | 569.4 ms | 579.9 ms | 1.8 s |
| `render.heatmap.small` | 592.5 ms | 600.9 ms | 597.8 ms | 616.1 ms | 1.9 s |
| `render.attribute_members.small` | 72.1 ms | 72.3 ms | 76.5 ms | 74.0 ms | 0.23 s |
| `render.attribute_time.small` | 96.7 ms | 96.7 ms | 100.1 ms | 98.5 ms | 0.31 s |
| `render.sankey.small` | 891.9 ms | 887.4 ms | 952.3 ms | 935.5 ms | 2.9 s |
| `render.cost_treemap.small` | 1.36 s | 1.37 s | 1.37 s | 1.38 s | 4.2 s |
| `render.capacity_map.small` | 266.2 ms | 266.6 ms | 274.6 ms | 268.9 ms | 0.83 s |
| `render.conversion_graph.small` | 252.4 ms | 254.4 ms | 260.6 ms | 256.7 ms | 0.79 s |
| `multi.statistics_bar.1.scale` | 630.4 ms | 639.9 ms | 631.9 ms | 642.7 ms | 2 s |
| `multi.statistics_bar.2.scale` | 1.27 s | 1.29 s | 1.28 s | 1.30 s | 3.9 s |
| `multi.statistics_bar.4.scale` | 2.52 s | 2.58 s | 2.59 s | 2.61 s | 7.9 s |
| `multi.statistics_bar.8.scale` | 9.23 s | 5.16 s | 13.39 s | 5.31 s | 41 s |
| `multi.statistics_bar.1.small` | 362.3 ms | 297.6 ms | 487.8 ms | 301.0 ms | 1.5 s |
| `multi.statistics_bar.2.small` | 741.2 ms | 593.6 ms | 1.04 s | 596.7 ms | 3.2 s |
| `multi.statistics_bar.4.small` | 1.78 s | 1.19 s | 2.96 s | 1.22 s | 8.9 s |
| `multi.statistics_bar.8.small` | 3.25 s | 2.37 s | 7.20 s | 2.40 s | 22 s |
| `multi.compute.1.scale` | 589.2 ms | 495.3 ms | 613.7 ms | 496.4 ms | 1.9 s |
| `multi.compute.2.scale` | 2.00 s | 982.4 ms | 4.68 s | 990.4 ms | 15 s |
| `multi.compute.4.scale` | 4.22 s | 1.97 s | 7.06 s | 1.97 s | 22 s |
| `multi.compute.8.scale` | 4.77 s | 3.95 s | 5.84 s | 3.96 s | 18 s |
| `multi.compute.1.small` | 248.0 ms | 241.5 ms | 311.5 ms | 252.6 ms | 0.94 s |
| `multi.compute.2.small` | 763.8 ms | 479.8 ms | 1.48 s | 485.7 ms | 4.5 s |
| `multi.compute.4.small` | 965.9 ms | 964.3 ms | 971.7 ms | 973.4 ms | 3 s |
| `multi.compute.8.small` | 1.93 s | 1.93 s | 1.94 s | 1.96 s | 5.9 s |
| `cache.hit.scale` | 24 µs | 27 µs | 29 µs | 35 µs | 0.02 s |
| `cache.hit.small` | 19 µs | 19 µs | 24 µs | 27 µs | 0.02 s |
| `export.nc.scale` | 785 s | 685 s | 824 s | 695 s | 2500 s |
| `export.nc.small` | 466.3 ms | 466.9 ms | 469.8 ms | 2.45 s | 7.4 s |

## 3a. Phase 2 (recordstats)

The same suite after the record and statistics layer moved into the standalone
`src/recordstats` package, run once with `make bench` on the baseline host
(Apple M1 Pro, 16 GiB) with a load average of 2 to 8 from unrelated work.
The baseline columns are pass 2, the quieter baseline pass. Every case id is
unchanged and every case is within its budget.

| case | baseline p50 | phase 2 p50 | baseline p95 | phase 2 p95 | p95 change | budget | result |
|---|---:|---:|---:|---:|---:|---:|---|
| `render.statistics_bar.scale` | 663.7 ms | 618.0 ms | 680.7 ms | 647.2 ms | -5% | 3.7 s | pass |
| `render.statistics_stacked_bar.scale` | 825.0 ms | 767.7 ms | 839.7 ms | 770.8 ms | -8% | 3.5 s | pass |
| `render.statistics_line.scale` | 2.07 s | 1.96 s | 2.13 s | 1.97 s | -8% | 8.6 s | pass |
| `render.statistics_area.scale` | 2.07 s | 1.96 s | 2.07 s | 2.09 s | +1% | 8 s | pass |
| `render.duration_curve.scale` | 1.58 s | 1.50 s | 1.84 s | 1.50 s | -18% | 16 s | pass |
| `render.heatmap.scale` | 2.07 s | 1.97 s | 2.07 s | 1.97 s | -5% | 8.8 s | pass |
| `render.attribute_members.scale` | 194.2 ms | 185.8 ms | 195.5 ms | 189.1 ms | -3% | 0.83 s | pass |
| `render.attribute_time.scale` | 1.93 s | 1.88 s | 1.94 s | 1.90 s | -2% | 8.7 s | pass |
| `render.sankey.scale` | 5.39 s | 5.21 s | 5.41 s | 5.21 s | -4% | 35 s | pass |
| `render.cost_treemap.scale` | 4.82 s | 4.57 s | 5.06 s | 4.59 s | -9% | 16 s | pass |
| `render.capacity_map.scale` | 673.4 ms | 637.8 ms | 679.3 ms | 642.1 ms | -5% | 2.1 s | pass |
| `render.conversion_graph.scale` | 861.9 ms | 829.2 ms | 862.0 ms | 832.5 ms | -3% | 2.6 s | pass |
| `render.statistics_bar.small` | 300.5 ms | 294.8 ms | 302.6 ms | 304.2 ms | +1% | 0.98 s | pass |
| `render.statistics_stacked_bar.small` | 348.0 ms | 340.9 ms | 349.6 ms | 342.9 ms | -2% | 1.1 s | pass |
| `render.statistics_line.small` | 602.2 ms | 590.4 ms | 605.6 ms | 593.7 ms | -2% | 1.9 s | pass |
| `render.statistics_area.small` | 601.1 ms | 587.8 ms | 611.3 ms | 597.8 ms | -2% | 1.9 s | pass |
| `render.duration_curve.small` | 571.7 ms | 559.5 ms | 579.9 ms | 563.3 ms | -3% | 1.8 s | pass |
| `render.heatmap.small` | 600.9 ms | 587.8 ms | 616.1 ms | 590.2 ms | -4% | 1.9 s | pass |
| `render.attribute_members.small` | 72.3 ms | 70.9 ms | 74.0 ms | 71.8 ms | -3% | 0.23 s | pass |
| `render.attribute_time.small` | 96.7 ms | 95.7 ms | 98.5 ms | 96.3 ms | -2% | 0.31 s | pass |
| `render.sankey.small` | 887.4 ms | 876.0 ms | 935.5 ms | 899.1 ms | -4% | 2.9 s | pass |
| `render.cost_treemap.small` | 1.37 s | 1.34 s | 1.38 s | 1.37 s | -1% | 4.2 s | pass |
| `render.capacity_map.small` | 266.6 ms | 263.2 ms | 268.9 ms | 265.1 ms | -1% | 0.83 s | pass |
| `render.conversion_graph.small` | 254.4 ms | 251.9 ms | 256.7 ms | 262.5 ms | +2% | 0.79 s | pass |
| `multi.statistics_bar.1.scale` | 639.9 ms | 607.3 ms | 642.7 ms | 612.1 ms | -5% | 2 s | pass |
| `multi.statistics_bar.2.scale` | 1.29 s | 1.22 s | 1.30 s | 1.22 s | -6% | 3.9 s | pass |
| `multi.statistics_bar.4.scale` | 2.58 s | 2.43 s | 2.61 s | 2.44 s | -6% | 7.9 s | pass |
| `multi.statistics_bar.8.scale` | 5.16 s | 4.88 s | 5.31 s | 5.03 s | -5% | 41 s | pass |
| `multi.statistics_bar.1.small` | 297.6 ms | 292.3 ms | 301.0 ms | 293.8 ms | -2% | 1.5 s | pass |
| `multi.statistics_bar.2.small` | 593.6 ms | 584.7 ms | 596.7 ms | 589.4 ms | -1% | 3.2 s | pass |
| `multi.statistics_bar.4.small` | 1.19 s | 1.17 s | 1.22 s | 1.19 s | -3% | 8.9 s | pass |
| `multi.statistics_bar.8.small` | 2.37 s | 2.34 s | 2.40 s | 2.35 s | -2% | 22 s | pass |
| `multi.compute.1.scale` | 495.3 ms | 465.8 ms | 496.4 ms | 468.1 ms | -6% | 1.9 s | pass |
| `multi.compute.2.scale` | 982.4 ms | 928.4 ms | 990.4 ms | 932.4 ms | -6% | 15 s | pass |
| `multi.compute.4.scale` | 1.97 s | 1.86 s | 1.97 s | 1.87 s | -5% | 22 s | pass |
| `multi.compute.8.scale` | 3.95 s | 3.73 s | 3.96 s | 3.86 s | -2% | 18 s | pass |
| `multi.compute.1.small` | 241.5 ms | 236.7 ms | 252.6 ms | 245.7 ms | -3% | 0.94 s | pass |
| `multi.compute.2.small` | 479.8 ms | 473.1 ms | 485.7 ms | 479.5 ms | -1% | 4.5 s | pass |
| `multi.compute.4.small` | 964.3 ms | 948.4 ms | 973.4 ms | 956.0 ms | -2% | 3 s | pass |
| `multi.compute.8.small` | 1.93 s | 1.90 s | 1.96 s | 1.94 s | -1% | 5.9 s | pass |
| `cache.hit.scale` | 27 µs | 21 µs | 35 µs | 26 µs | -27% | 0.02 s | pass |
| `cache.hit.small` | 19 µs | 19 µs | 27 µs | 24 µs | -11% | 0.02 s | pass |
| `export.nc.scale` | 685 s | 684 s | 695 s | 689 s | -1% | 2500 s | pass |
| `export.nc.small` | 466.9 ms | 466.2 ms | 2.45 s | 492.2 ms | -80% | 7.4 s | pass |

Three cases moved by more than 20%, all downward, and two of them are cases
where the baseline pass 2 p95 was an outlier against its own p50 and pass 1
(for example `export.nc.small` 2.45 s on 0.47 s), so that is baseline noise and
not a speed-up. The p50 columns match the baseline within a few percent
throughout, so the restructure left the read path's cost unchanged. No case
moved up by more than 20%. The open cases of that pass measured the old
bare-open and view-entry functions and left with them; section 3b has
their replacements.

## 3b. Phase 3 (record cache): open cases

`open_record` now returns a reader on a process-cached `RecordViews`. Two runs
on the baseline host, the higher p95 sets the budget (the host carried a load
average of 30 or more from unrelated work during the second run).

| case | p50 | p95 | budget |
|---|---:|---:|---:|
| `open.miss.scale` | 8.0 ms | 9.9 ms | 0.030 s |
| `open.miss.small` | 6.9 ms | 7.8 ms | 0.024 s |
| `open.hit.scale` | 53 µs | 59 µs | 0.02 s |
| `open.hit.small` | 48 µs | 57 µs | 0.02 s |
| `open.first_views.scale` | 185 ms | 221 ms | 0.67 s |
| `open.first_views.small` | 64 ms | 76 ms | 0.23 s |

A miss is the DuckDB connection and metadata only (the views build lazily), so
it costs what the old bare `open_record` did, 8 ms. A hit is a cursor off the
shared views, three orders of magnitude cheaper than the 147 ms the old warm
view entry cost. The first static and output view queries still cost
about 0.18 s at scale on a cold record, now paid once per cached record and not
once per open.

## 3c. Map cases

The map services on a warm record (`tests/benchmarks/test_map.py`, 20 calls each,
the record cache warmed by the untimed warmup call). Two runs, the higher p95
sets the budget; the p50 and p95 below are from the second run (the first gave
0.2006/0.2074, 0.0491/0.0511, 22.2/27.4 s and 0.0699/0.0859 for the cases that
differ most).

| case | p50 | p95 | budget |
|---|---:|---:|---:|
| `map.geo.scale` | 203 ms | 212 ms | 0.64 s |
| `map.geo.small` | 79 ms | 82 ms | 0.25 s |
| `map.values.static.scale` | 114 ms | 130 ms | 0.39 s |
| `map.values.static.small` | 49 ms | 51 ms | 0.16 s |
| `map.values.stepped.scale` | 22.4 s | 29.2 s | 88 s |
| `map.values.stepped.small` | 68 ms | 86 ms | 0.26 s |

A static read is one statistics call and costs a fraction of a second at scale.
The stepped read at scale pays for a weekly energy balance over 8760 hourly
steps and every bus, which costs two orders of magnitude more; its budget
follows the rule and records that cost, it does not endorse it.

## 4. Budget rule

`BUDGETS[case] = max(0.02, 3 x p95)`, where p95 is the higher of the two
passes, rounded up to two significant figures (35 for 34.59, 0.027 for 0.0264).
The factor of 3 covers the CI runner's slower cores against the measuring host
(an Apple M1 Pro) and the run-to-run noise at 3 to 5 samples, where p95 is the
maximum. A case without a budget is measured and never fails. The budgets are
literals in `tests/benchmarks/budgets.py`, and `tests/backend/services/charts/test_bench_budgets.py`
fails when a case id exported by a benchmark module has no budget or a budget
names a case that no longer exists.

## 5. Observations

All ratios use pass 2, the quieter pass, with pass 1 in parentheses where it
differs.

- **Open cost as a share of a render.** A cache hit costs about 50 µs and a
  miss 8 ms, negligible against any render. What remains is the lazy view
  build on a cold record, 0.18 s at scale and 0.06 s at small, paid by the first
  statistic on a record and by none after it while the record stays cached.
- **Chart overhead over `compute_statistics`.** At one network the chart
  render costs 0.64 s against 0.50 s for the compute alone at scale (+0.15 s,
  +29%), and 0.30 s against 0.24 s at small (+0.06 s, +24%). In pass 1 the gap is
  smaller (0.63 s against 0.59 s), within that pass's noise. The statistics
  engine is the cost, and the chart layer on top is a fraction of it.
- **Scaling from 1 to 8 networks.** Linear. At scale `statistics_bar` goes
  0.64, 1.29, 2.58, 5.16 s for k = 1, 2, 4, 8 (8.1x), and `compute_statistics`
  0.50, 0.98, 1.97, 3.95 s (8.0x). Small is the same (0.30 to 2.37 s, 8.0x). Pass 1
  had outliers (9.2 s at scale and k = 8) that pass 2 did not reproduce, so
  nothing here shows worse-than-linear growth. The same reused record path
  keeps the page cache warm, so distinct networks may do worse.
- **Hit against miss.** A chart LRU hit is about 27 us at scale and 19 us at
  small, against 0.64 s and 0.30 s for the miss: four orders of magnitude, and
  independent of record size. A hit never opens a record.
- **Export.** `export.nc.scale` costs 685 to 785 s (11 to 13 min) per call,
  and `export.nc.small` 0.47 s. It is the one case that dominates the suite
  runtime and is the clearest candidate for background execution if exports
  are ever requested synchronously. Its budget is 2500 s.

## 6. The record cache

The cache the old decision rule asked for is built, in `src/recordstats/cache.py`:

- **Key.** Record path plus the manifest's mtime, so a record rewritten in place
  is a plain miss and the stale entry ages out.
- **One cursor per caller.** The cache shares one `RecordViews` (connection,
  view registry, lazily read schema facts) per record; every `open_record`
  hands out its own DuckDB cursor, so concurrent requests on a thread pool never
  share a cursor. The engine's scratch objects are TEMP objects on that cursor.
- **Lazy init.** A miss opens the connection and metadata only; the static and
  output views are created on first use and then shared.
- **Eviction on release.** The cache is an LRU of `record_cache_size` records
  (default 8, per process, set by `bootstrap`). An entry evicted while a reader
  still holds it is closed by the last release, never under it.

The chart LRU still returns hits before any open, so the record cache serves
misses, non-chart statistics calls and the map, which opens a record once per
request. A test pins that count: one `GET /map` opens once, the next opens zero
times.
