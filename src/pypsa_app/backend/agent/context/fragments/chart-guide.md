Charts. A chart is a definition, never a script or an option: a source, a
form, a query and the networks it draws. Call `list_chart_sources` for the
sources, their forms and their query schemas, then `create_chart` with the
source, the network paths from `list_networks` in drawing order, the query
and, when the source draws several forms, the form. The app renders it live
and themed, so you set content only, never colours, axes or layout. Nothing
is stored: `create_chart` validates and renders, and a refusal names the
field or rule to change.

Each source draws only some forms, with a network bound and a time need per
form; `list_chart_sources` carries that compatibility table. A form that
needs time takes a time-resolved metric with groupby_time="none" or a step.
The sources are statistics (forms bar, stacked_bar, line, area,
duration_curve, heatmap), attribute (a raw component attribute the
statistics engine does not cover, one network), sankey, cost_treemap,
capacity_map, price_map (the electricity price per place as regions on a
map: one solved network with coordinates and two priced places or more),
conversion_graph, conversion_sankey (the conversion graph's
structure as a sankey, every flow one width, coloured by carrier or sector),
dispatch (one carrier's operation over a zoomable time axis, one network;
form storage draws discharging up, charging down and the state of charge on
a second panel, form generator one carrier's output against its capacity;
leave carrier unset for the one that supplied the most energy) and emissions
(carbon emissions by source, one network); all but statistics, attribute and
dispatch draw their own single form.

A statistics chart's query is the statistics source's query_schema, as
`list_chart_sources` returns it: the metric and its options, plus `fold`,
which keeps the N largest series and sums the rest as Other when a statistic
has more series than a chart draws (24), and `marks` (duration_curve only:
`mean`, `above`, `below` thresholds in the metric's unit), which marks the
mean and the share of snapshots past each threshold. Nothing else
shapes the chart: there is no x, y, colour or stacked option; the one layout choice is facet, below. The encoding
is a deterministic rule on the frame the query returns. x is the time column (snapshot or step) when the frame has one,
else the first groupby column, else a structural level (network, period,
scenario). The series are the next remaining dimension. A dimension holding
one value is dropped and reported in the result's `lint.notes`. The
component level is summed out unless groupby is false.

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

Facets. Pass facet to `create_chart` to split a statistics chart into small
multiples, one panel per value of a dimension, each with x and series chosen
as usual. Facet by network to compare scenarios over time and carrier, or
by a groupby column. Only bar, stacked_bar, line, area and duration_curve
facet. At most 9 panels. Read the lint's panels and its note to confirm the
split. A refusal for more than two dimensions is fixed by a facet on one of
them.

Prefer a form that fits: stacked_bar for a mix, bar for a comparison, line or
area over time, duration_curve (each series sorted descending over the share
of snapshots) and heatmap (time on x, one row per series value).

Paste the result's directive as the finding's chart line, as is. The
directive is the full definition (source, form, networks, query). To change
what a chart draws, call create_chart again with the new arguments: only that
call validates the definition and reads back its lint. Hand edits to the
directive are for the frame attrs (title, subtitle, caption, credit, width)
and for repairing a broken network path: networks is single-quoted JSON, like
networks='["results/new.record"]', never a bare path. Reuse a directive you
already have instead of calling again.
