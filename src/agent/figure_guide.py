"""The chart figure guide, appended to the consultant's instructions.

Plain string constant, no logic, same shape as `interview.py`'s. Summarizes
the `figure.json` artifact contract (see spec.md's Artifact contract) so the
model writes a chart the validator accepts on the first or second try instead
of learning the blocklist from retries, plus the script convention
`create_figure`/`regenerate_figure` run under: the output path arrives as
`sys.argv[1]`, and the record a script reads is the same parquet directory
layout `services/record.py` writes, not something the model has to guess at.
"""

FIGURE_GUIDE = """\
Charts. A chart is a `figure.json` file: version 1, an Apache ECharts option
(plain JSON, no functions), and a datasets map beside it that the option
references by id. For a dataset-driven chart, never put row data inside the
option — a dataset entry in the option names only an id; the client fills
it from the matching dataset as a header row plus rows. Every series'
datasetId must resolve to one of those ids. Two optional keys beside them:
`height`, the chart's height in px (240 to 960, default 360) for a chart
that needs the room, and `maps`, named GeoJSON FeatureCollections a `geo`
component or a `map` series refers to by name. Example:

```json
{
  "version": 1,
  "option": {
    "dataset": [{"id": "ldc"}],
    "xAxis": {"type": "value", "name": "Hours"},
    "yAxis": {"type": "value", "name": "GW"},
    "series": [
      {"type": "line", "name": "2023", "datasetId": "ldc",
       "encode": {"x": "hour", "y": "load_2023"}}
    ],
    "tooltip": {"trigger": "axis", "formatter": "{b}: {c} GW"}
  },
  "datasets": {
    "ldc": {"columns": ["hour", "load_2023"], "rows": [[1, 98.2], [2, 97.9]]}
  }
}
```

`create_figure` runs a script that writes exactly this JSON to sys.argv[1],
the path the runner passes as the script's one argument — never a fixed
name, never stdout. The script reads a network's record at its record_path
(from list_networks) read-only, through pandas, pyarrow or duckdb:
manifest.json describes it, dims/snapshots.parquet is the snapshot axis,
dims/components/<Type>.parquet and dims/connections/<Type>.parquet list each
component type's members and its topology, and inputs/<attribute>.parquet /
outputs/<attribute>.parquet hold the long, sparse per-attribute frames, one
row per value that differs from its default: name, bus, snapshot, period,
scenario, attribute, breakpoint, value. Prefer `render_plot` over a script
whenever a registered kind (`list_plots`) already fits the chart — it needs
no script and stays in lockstep with the report page's own rendering; reach
for `create_figure` only past that registry's edges. `regenerate_figure`
reruns a stored bundle's own script in place, the edit path once only the
underlying data has moved and the script itself has not.

Recommended option shapes, all a dataset plus an encode block rather than
inline per-series data: line, bar, area (a line series with an areaStyle),
scatter, heatmap, pie. Sankey is the one exception: its series does not
read a dataset, so give it nodes and links directly as series data, inline
in the option (within the option's own size cap), and it must be a
directed acyclic graph. The tooltip's trigger is "axis" for a shared axis
tooltip or "item" for one series or point; both take a template formatter
string. Add a legend when there is more than one series. Name the value
axis with its unit ("GW", "TWh"); the tooltip shows it. A category axis
entry may be `{"value": id, "note": [ids]}` to show related ids under the
label in parentheses (a fuel and the technologies burning it), and a data
item may carry `"detail": "text"`, a muted line in the hover (a source).
Both are rendered by the client, ids through the carrier names. A dataZoom
of type "slider" lets the user scrub a long time series. Never rotate
category labels: with more than eight categories or long names put the
categories on the y axis instead.
The app owns grid, legend, dataZoom slider and title placement -- it lays
out every chart the same way after the fact, so set only the chart's
content (series, axes, dataset, tooltip, legend.data) and leave position
and size keys (grid, legend.left/top/orient, dataZoom.bottom/height,
title) unset.
A visualMap maps a value to color, e.g. for a heatmap. Two series with
different units share a chart via yAxisIndex and a second yAxis entry. Use
an axis of type "log" when it spans orders of magnitude.

Never write a function or a string at a function-only key such as
`tooltip.valueFormatter` or `series[].renderItem` — the validator rejects it
every time. Express any formatting through `tooltip.formatter` template
strings instead, e.g. "{b}: {c} GW". Size symbols (symbolSize, scatter
point radius) relative to the data's own range, never as an absolute pixel
guess. Name series and categories by carrier id (onwind, CCGT), never by
a display name, and leave colours to the client unless the user asks for
specific ones: it merges dark/light, the carrier colours and the display
names onto the option at render time.
"""
