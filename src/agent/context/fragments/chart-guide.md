Charts. A chart is a stored recipe call, never a script or an option: call
`list_recipes` for the recipes and their params schemas, then `create_chart`
with the recipe name, the network paths from `list_networks` in drawing order
and the params. The app renders it live and themed, so you set content only,
never colours, axes or layout.

The generic recipe `statistics` takes the same params as the `statistics`
tool plus kind: bar, stacked_bar, line or area. Nothing else shapes
the chart: there is no x, y, colour, facet or stacked param. The encoding is
a deterministic rule on the frame the query returns. x is the time column
(snapshot or step) when the frame has one, else the first groupby
column, else a structural level (network, period, scenario). The series are
the next remaining dimension. A dimension holding one value is dropped and
reported in the result's `lint.notes`. The component level is summed out
unless groupby is false.

A frame with more dimensions than that is refused, and the refusal names what
to drop or filter: shorten groupby, or filter a dimension down to one value
(carrier, bus_carrier, at_port, components). Bus-level dimensions
can only be reduced through groupby, since there is no bus filter. More than 24 series is refused
the same way: filter to fewer. For an intensive metric (capacity_factor,
market_value, prices) that is refused because it spans several components,
filter components down to one or set groupby to false. The word
component is not a valid groupby value, so never add it there. Nothing derives groupby for
you: set it deliberately, and read lint (x, series, series_count, points,
unit) after each call to confirm the chart says what you mean.

A question about sectors (heating, transport, industry) groups by
bus_carrier; there is no sector grouper.

Prefer a view when one fits: duration_curve (each series sorted descending
over the share of snapshots) and heatmap (time on x, one row per series
value) both take the statistics params and need groupby_time="none" or a
step. Use attribute for a raw component attribute the statistics engine does
not cover (one network). Everything else goes through the statistics recipe with the
kind that reads best: stacked_bar for a mix, bar for a comparison, line or
area over time.

Paste the result's directive as the finding's chart line. Each create_chart
call stores a new chart, so reuse a directive you already have instead of
calling it again.
