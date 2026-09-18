"""The chart figure guide, appended to the consultant's instructions.

Plain string constant, no logic, same shape as `interview.py`'s. Summarizes
the `figure.json` artifact contract (see spec.md's Artifact contract) so the
model writes a chart the validator accepts on the first or second try instead
of learning the blocklist from retries.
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

Write `figure.json` with `write_file`, then call `attach_figure` on it.
Re-attaching with the same figure id replaces the chart in place instead of
adding a second one, the edit path for a revised chart.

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
Both are rendered by the client, ids through the carrier names. A dataZoom of type
"slider" lets the user scrub a long time series; give it room with
grid.bottom of 80 or so. Never rotate category labels: with more than
eight categories or long names put the categories on the y axis instead.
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
