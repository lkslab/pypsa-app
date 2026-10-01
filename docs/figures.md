# Figures: how a results chart is made, and how to refine the look

Hand-off for a session whose job is to make the charts look better. Read this
first, then run the render loop below before touching anything.

## The pipeline in one paragraph

The consultant (chat model) calls `analyse_results(run_id, primary, request)`.
That spawns a nested LLM, the results analyst (`src/agent/results_analyst.py`),
with a fresh context: run id, primary scenario, an optional free-text request,
and the study framing rendered from `specs.yaml` (question, extraction,
carriers, scenarios, emissions_target). The analyst writes pandas/pypsa scripts
and runs them in the checkout with `run_python`, reads the printed JSON, and
calls `draw_figure(kind, data, name, title, caption)`. That posts to
`POST /agent/project-figures/draw`, where a fixed backend template lays the
chart out as a `figure.json`, the validator checks it, and it is stored as a
project figure bundle under `.pypsa-app/figures/<id>/` (an empty `generate.py`,
`meta.json` with `regenerable: false`, the anchor `name` and the draw kind), the
same shape `create_figure` writes, so chat and the report reference it by one
`::figure{id="..."}` directive and the human Regenerate pill knows there is no
script to rerun. The client binds the stored spec at render time: carrier
colours, display names, tooltips, the card height, and map registration. So
there are three layers:

| Layer | Where | What decides |
|---|---|---|
| Extraction (LLM) | `src/agent/results_analyst.py` instructions, `run_python` | which numbers, which carriers, which scenario |
| Layout (fixed Python) | `src/pypsa_app/backend/services/agent/figure_templates.py` | axes, grids, stacking, sorting, heights, palette |
| Look (fixed TypeScript) | `frontend/app/src/components/chart/figure-spec.ts`, `house-style.ts`, `lib/registry/style.ts` | colours, names, tooltip text, fonts, background |

The analyst never writes an ECharts option for the standard charts. Only
`fig-extra` (a chart the user asked for that no template fits) is free-form,
written as a `figure.json` and stored with `attach_figure(path, name, title,
caption)`, a scriptless bundle like a drawn one; the guide it follows is
`src/agent/figure_guide.py`. The report writer lists a session's bundles over
`GET /agent/project-figures` (each with its anchor and directive) and pastes
the directive line after the slot's anchor; the referee accepts a required
figure only as a `::figure`/`::plot` line whose id names a bundle of the
project, never a markdown image.

## Network figures without a run

Bob (the main agent, `src/agent/bob.py`) charts a network the user brought, or a
promoted one, through the network analyst (`src/agent/network_analyst.py`) and
its `plot_network` dispatch. Nothing there scripts pypsa: the analyst names a
kind and the app draws it from the record with
`POST /agent/networks/{id}/figures`, so it works with no exec config, no run and
no `.nc` in the checkout. `services/agent/network_charts.py` computes each
payload off the record (`services/record.py`'s SQL door and the map services,
never a rebuilt pypsa network, which carries none of the record's outputs) and
`services/agent/network_figures.py` pushes it through the same templates as the
results analyst's charts:

| kind | template | anchor | needs results |
|---|---|---|---|
| `conversion_graph` | `conversion_graph` | `net-structure` | no |
| `capacity_bars` | `grouped_bars` (brownfield, plus model investment once solved; `colour_by: category`) | `net-capacity` | no |
| `capacity_map` | `capacity_map` | `net-capacity-map` | no (on request only: the workspace's map lens shows it live) |
| `energy_flows` | `sankey` | `net-energy-flows` | yes |
| `dispatch` | `energy_balance` (auto-resampled to stay under 4000 snapshots) | `net-dispatch` | yes |
| `cost_treemap` | `cost_treemap` | `net-extra` | yes |
| `cost_bars` | `cost_breakdown` (one stack, a block per carrier) | `net-extra` | yes |

One chart over several networks goes through `POST /agent/networks/figures/compare`
(2 to 8 network ids, the first the reference, labelled by the rows' names with
an id tag where two share one):

| kind | template | anchor | needs results |
|---|---|---|---|
| `capacity_compare` | `grouped_bars` (one series per network, reference first) | `net-capacity` | no (`optimal` needs every network solved) |
| `cost_compare` | `cost_breakdown` (one stack per network, a carrier kept apart when it is of size in any of them) | `net-cost` | yes, every network |

Every draw returns the figure reference plus a small `summary` (the totals
and top carriers the chart was drawn from) and `notes` (what was folded or
dropped); the analyst quotes the summary, never its memory. The `net-*` anchors
keep clear of the results analyst's `fig-*`, since a handed-over session holds
both; the report writer maps them onto its slots when no `fig-*` chart exists
(`net-capacity-map` -> `fig-capacity-map`, `net-energy-flows` ->
`fig-energy-flows`, `net-dispatch` -> `fig-dispatch-weeks`, `net-cost` or a
cost comparison -> `fig-result`). For a chart no kind fits,
`POST /agent/networks/statistics` answers
`n.statistics` by name (with an app-side `resample` and a size cap) and the
analyst draws the numbers with `draw_figure`, which no longer needs the
checkout unless a `regions_file` is passed.

## The contract

`figure.json` is `{version: 1, option, datasets, height?, maps?}`, validated by
`validate_figure` in `services/agent/figure_spec.py`: option under 256 KiB,
200k dataset cells, 50 series, no function keys, no `backgroundColor`, no `<`
in formatter strings, `height` 240 to 960 (default 360), `maps` a dict of
named GeoJSON FeatureCollections (Polygon/MultiPolygon with `properties.name`,
300k coordinates total) that every `geo.map` and map series must name.
Series names and category values are carrier ids (`onwind`, `CCGT`), never
display names: the client resolves both colour and name from the id.

## Templates and house style

Kinds: `grouped_bars`, `stacked_bars`, `cost_breakdown`, `cost_treemap`,
`energy_balance`, `sankey`, `capacity_map`, `conversion_graph`,
`emission_pathways`, `duration_curves`, `time_series`, plus `assumptions` (called by `assumptions_figure.py`, not a
draw kind). `draw(kind, data)` dispatches; payloads are pydantic models in the
same module; a bad or undrawable payload raises `FigureTemplateError` (422,
message names the problem, e.g. the sankey cycle's nodes).

House style lives as module constants at the top of `figure_templates.py`:
legend below the chart, plain type (every entry visible, wrapped over as
many rows as the card's width needs; the client's `bindFigure` counts the
rows and pushes every box with a numeric `bottom` up by their height, so a
template reserves no room for it), square icons; grid `containLabel` with
fixed px margins; `barMaxWidth` 40; `hideOverlap` labels; value axes named with the
unit; `SCENARIO_PALETTE` (Okabe-Ito order) as explicit `itemStyle.color` on
scenario and horizon series. Rules worth knowing before changing one:

- Labels are never rotated. Past 6 categories or an 18-character label, bars go
  horizontal, sorted by the first series, height growing with the count.
  Vertical category labels wrap (`overflow: "break"`).
- A vertical value axis' unit is rotated at the axis middle and the grid gets a
  44 px left margin for it (`containLabel` does not reserve room for names).
  Horizontal charts put the unit under the axis instead.
- Single-series bars use `colorBy: "data"` so each carrier gets its colour;
  `grouped_bars` with `colour_by: "category"` does the same for several series
  and tells them apart by shading (grey swatches in the legend), as the
  capacity chart's brownfield and model investment bars.
- `energy_balance` is the ECharts "area-rainfall" shape: two grids, supply
  stacked on grid 0, withdrawal stacked and `inverse` on grid 1, top x axis
  labels in the gap, linked axis pointer, slider plus inside dataZoom on both,
  time axis with a day/hour formatter. At most 4000 snapshots. Both grids are
  pixel rects (`top`/`height` above, `top`/`bottom` below), never a
  percentage split: the report grows the card for a wrapped legend and lifts
  the lower grid's `bottom` by that height, which a percentage rect would
  hand to the lower grid until it vanished. An area under `MIN_AREA_SHARE`
  (0.5%) of its own side's total is left out of the chart and the legend,
  named in the notes; a carrier on both sides (storage) keeps a dataset
  column per side (`supply:PHS`, `withdrawal:PHS`) and one legend entry.
- `sankey` checks the graph is a DAG and owns the layout ECharts would
  otherwise improvise. Each node gets an explicit column (`depth`): the longest
  path from a source, sinks in the last column, except the leak sinks
  `curtailment` and `losses`, which sit right after the deepest of their
  sources so their ribbons do not cross the plot. A node that would draw
  under 3 px keeps its name for the tooltip only, so a dense chart's thin
  flows do not stack labels over each other. Within a column the data
  order holds, then the leak nodes, then a store's `<store> charging` /
  `<store> discharging` halves, so both halves end at the same bottom edge
  (ECharts 6.1 has no circular links; a store stays two nodes). ECharts gives
  every column one global gap, so a column with fewer nodes would be shorter
  by the missing gaps and drift to the bottom; the template pads each column
  to the widest one's slot count with invisible zero-value spacer nodes (a
  zero-width space starts their names), spread over the gaps, or split above
  and below a lone node to centre it, and sets `layoutIterations: 0` so the
  data order is what is drawn. A column still ends short when its values
  genuinely sum to less than the widest column's. The right margin comes from
  the longest sink name.
- `capacity_map` merges the bundled Europe outline
  (`services/agent/basemaps/europe_countries.json`, built by
  `scripts/build_basemap.py`) with the study's regions into one map named
  `study`, frames `boundingCoords` on the buses, places one pie per bus with
  `coordinateSystem: "geo"` and a px radius `6 + 22 * sqrt(total / max)`, and
  pins any `visualMap` to the region series so it never recolours the pies.
  Without coordinates it falls back to `stacked_bars`.
- The three line kinds share one look (width-2 lines, no symbols, a cross
  axis pointer, `emphasis.focus: series`) and colour their series from
  `SCENARIO_PALETTE` in data order, written into both `itemStyle.color` and
  `lineStyle.color` (the client skips a series once either is set; with only
  the item style ECharts would draw the line in its own palette). Their series
  are regions, buses, scenarios or pathways, never carriers. Past eight
  series the lines thin to 1.2 px at 0.85 opacity. A value below zero adds a
  dotted zero mark line and pins the x axis to the bottom (`onZero: false`).
  - `emission_pathways`: history as a grey line to a `markPoint` dot labelled
    with the last data year and value, the first-year level as a dotted
    `markLine`, two `markArea`s labelling the halves ("Historical data",
    "Projections", the latter shaded at 0.08), every projection prepended
    with the today point and drawn dashed with an `endLabel` of its name
    (`labelLayout.moveOverlap: shiftY`); no legend, 130 px right margin for
    the end labels. The years are a category axis (a value axis prints
    "1,990") with one dataset row per calendar year of the span, labels and
    ticks every decade (every five years under a 40-year span), and
    `connectNulls` on, so a pathway runs straight across a year only another
    pathway has. The today label sits above the dot when the history falls
    into it and below when it rises.
  - `duration_curves`: each series sorted descending and resampled to a
    shared grid of at most 400 quantile points over 0-100 % of its hours
    (`_resample_sorted`), so an hourly and a three-hourly year share an axis
    and thirty hourly years cost 12k cells. The x axis is named "Share of
    hours (%)"; the tooltip takes the unit from the series' own y axis, not
    from the first named value axis.
  - `time_series`: one line per series over the shared time axis, `dataZoom`
    inside always and the slider past 1000 snapshots, at most 4000 snapshots
    (resample a year to daily means). A `bands` entry draws two silent
    stacked lines under the series name (an invisible floor at `low`, an
    area of `high - low` at 0.15 opacity in the series' colour), named with a
    leading zero-width space and kept out of the legend by an explicit
    `legend.data`.
- `cost_breakdown` is total system cost per scenario: one stack per scenario,
  one series per carrier, in the order given. Nothing is sorted (a sweep reads
  left to right), which is why it is not `stacked_bars`. Series are named by
  carrier id and carry no colour; a revenue is a negative value and ECharts
  stacks it below zero. Vertical up to twelve scenarios, horizontal past that
  or with a name over 18 characters (first scenario on top). The tooltip
  triggers per item, since an axis hover over forty carriers lists them all.
  At most 50 components: the validator caps a figure at 50 series
  (`MAX_SERIES`), so the template refuses past it rather than let `_finish`
  raise, and tells the analyst to fold the small carriers into "other".
- `cost_treemap` is one scenario's cost as a treemap: sectors outside,
  carriers inside, sized by cost. Sectors are listed in first-appearance
  order with `other` last for items without one; one sector, or none, draws
  the carriers flat with no header band. ECharts places cells by size (its
  default `sort`), so the payload order governs the palette and the data
  listing, not the position. `colour_by="carrier"` (default) leaves the
  leaves uncoloured and fills the sector headers `_NEUTRAL`, so the client
  colours the leaves and skips the headers; `colour_by="sector"` writes the
  sector's palette colour on header and leaves alike with a hairline white
  border between leaves, so the client leaves the tree alone. ECharts paints
  a parent's header band and the gaps between its children with the node's
  `borderColor`, not its `color`, so a sector carries the header colour as
  both; the invisible root gets `upperLabel.show: false` (else it reserves
  an empty band under the breadcrumb) and a transparent border colour. The series is
  always `colorBy: "data"`, the client's per-item trigger. `levels[k]` styles
  the nodes at depth k (0 the invisible root, 1 sectors, 2 carriers); a
  level's colour ranges would map onto its children, so none are set.
  Zeros are dropped and duplicates refused. A negative component is a
  revenue: ECharts would clamp it to zero unseen, so the revenues get a
  second treemap below the cost one, each panel titled ("Cost", "Revenues",
  with the scenario appended when given), with its own breadcrumb and its
  own scale, so a small revenue still reads; the tooltip template carries
  `{a}`, the panel name, and the two wanted heights scale down together
  when the card would exceed the cap. The sector palette is assigned over
  both panels, so a sector keeps its colour across them. Click a sector to zoom (`nodeClick: "zoomToNode"`, `roam` off),
  the breadcrumb sits top-left and its root crumb is the series name (the
  payload's `scenario`, else "Total"); `leafDepth` is never set, so every
  level shows at once. Label colours are pinned white: ECharts 6 label
  defaults follow theme tokens and flip in the dark theme.
- `assumptions` draws one vertical-bar panel per quantity (investment per
  kW, storage per kWh, efficiency, fuel cost; lifetime is not charted), each
  over only the technologies the cost table actually provided it for
  (`has_<attr>` columns from `prepare_costs_table`); a panel nobody provided
  is dropped, a capex in neither kW nor kWh (DAC) is not charted. Panels
  flow into rows of at most 7 technologies, in order, each joining the first
  row with room (`_pack_rows`); a row grows when its labels need more than
  two lines (`_label_metrics`, estimated from the ids since names are the
  client's) and the label font steps 11/10/9 px until the longest word fits
  the slot. Bars are always coloured by carrier (`colorBy: "data"`) with
  rounded tops; one horizon adds value labels, several horizons tone each
  later one down (`itemStyle.opacity` from 1 to 0.35) with a legend of grey
  swatches at the same opacities and no labels. `storage_links` (default
  `STORAGE_LINKS` in `assumptions_figure.py`) names a storage's charger and
  discharger: the mean of their investments is its per-kW bar, the product
  of their efficiencies its round trip. `fuel_of` (default `FUEL_OF` there)
  keys the fuel panel by the fuel: the category entry is
  `{"value": "gas", "note": ["CCGT", "decentral gas boiler"]}` and the
  client shows the consumers under the label in parentheses and in the
  hover header; a fuel listed as a technology shows on its own. Every bar
  item carries its row's source as `detail`, a muted hover line. The efficiency panel is points: a `CapacityFactor`
  draws a range (line, two points named by region) with a mean dash and,
  when the slot is wider than 110 px, a "capacity factor" tag; an
  `Efficiency` is a point tagged with its kind (COP, round trip) whose side
  products are hollow points labelled "0.08 electricity"; the table's own
  efficiencies are plain points. `sectors` maps technology to sector: where
  a panel holds more than one, a data-less series on a hidden value axis
  spanning the slots draws a dashed `markLine` between sectors and names
  each in a transparent `markArea` (a fractional category position rounds
  to a slot, hence the extra axis; it sits at the bottom with labels off,
  or `containLabel` reserves room for it). Grouped panels get 45 % headroom
  so sector names clear the tallest value label. `details` (per horizon and
  technology) replaces a bar's source line in the hover, for a value the
  user changed. Round trips are automatic; the rest of these inputs come
  from the assumptions plan (next section) in production and the gallery
  alike.

### The assumptions plan and the planner

What the chart shows for a study is an `AgentAssumptionsPlan`
(`schemas/agent.py`): ordered technology ids, sector groups that partition
them, efficiency kinds (`cop`, `round_trip`) and side products per row.
Two layers produce it:

- **Deterministic** (`services/agent/assumptions_plan.py`): `default_plan`
  is the electricity config's carriers (`TECH_MAP`) plus, for every sector
  the specs' `sectors` key settles (`all` means every one), the curated
  rows of `SECTOR_TECHNOLOGIES`; rows are grouped by the static `SECTOR_OF`
  (unlisted means Power), heat pumps are `cop`, and side products are the
  `efficiency-electricity` / `efficiency-heat` parameters the raw rows
  carry (`prepare_costs_table` keeps every raw parameter as a column). A
  consultant-given technology list goes through `explicit_plan` (same
  grouping, nothing added) and skips the planner. `template_args` turns a
  plan into the template's `sectors` map and `Efficiency` values read off
  the tables.
- **Planner** (`src/agent/assumptions_planner.py`, registered last in
  `SUBAGENTS`): a tool-less nested agent the `show_assumptions` tool
  dispatches when no technologies are given and the turn has a model. It
  GETs `/agent/figures/assumptions/catalogue` (rows the tables hold, with
  units, provided attributes and side products, plus the default plan),
  reads the specs and the topic and carrier cards it names (trimmed:
  title, summary, when to use, approach or `out_of_box.covers`), and
  returns a typed `AssumptionsPlan` in one request (`PLANNER_REQUEST_LIMIT
  = 2`). The tool POSTs it as `plan`; `validate_plan` drops unknown rows,
  caps at 12, repartitions the groups (a trailing "Other" block) and keeps
  side products only where the data has them, noting each drop in the
  response's `notes`; a plan that keeps nothing yields the default. The
  tool's result carries `planner` (`planned` with the summary, `skipped`
  with a reason, or `failed` with the error) beside the figure reference,
  which stays top-level for the chat's figure chip.

Two more production inputs ride along in `show_assumptions`:
`renewable_profiles.capacity_factors` reads
`resources/<run.name>/profile_<tech>.nc` from the checkout when a run has
built them (per country, `p_nom_max`-weighted mean availability; lowest and
highest country and the overall mean; nothing when the file is missing,
unreadable or single-country; offwind-ac/dc pool into `offwind`), and the
specs' `assumptions` entries (`"<technology> <parameter> <value> <unit>
(<horizon>)"`, `parse_overrides` / `apply_overrides` in
`assumptions_figure.py`) are applied to the tables with the derived costs
recomputed and the bar's hover reading "investment changed by you from
1383.31 (DEA technology catalogue)"; entries that parse or match nothing
land in `notes`.

## Client binding

`bindFigure(spec, style)` in `figure-spec.ts` returns `{option, height, maps}`.
It colours item, line and area styles by carrier, materialises dataset-driven
pies into items so they can be coloured, installs `legend.formatter`, category
`axisLabel.formatter`, pie and sankey `label.formatter`, and an HTML tooltip
formatter that shows display names and appends the value axis unit. Names come
from `lib/registry/carriers.ts`: the focused network's Carrier table first,
then the static `pypsa-eur-style.json` (generated from pypsa-eur's
`plotting.default.yaml` by `scripts/gen_carrier_style.py`, with an `EXTRAS`
dict for technology-data names and flow nodes like "load" or "exports"), then a
hash colour and the raw id. `house-style.ts` holds the one option merged into
every chart (transparent background, inherited font). Maps are renamed to a
content hash before `registerMap`, because ECharts has no unregister.

Cards: `features/assistant/FigureCardView.tsx` (720 px in the gallery, chart
slot height from the spec), `FigureGalleryPanel.tsx` (the Figures tab, refused
variants shown as a "refused" card).

## The render loop: judge by eye without a browser

```
make render-gallery
```

Dumps `gallery()` (`services/agent/figure_gallery.py`) to JSON, binds every
variant through the real `bindFigure` with the static style in node
(`frontend/app/scripts/render-gallery.mjs`, ECharts SSR to SVG, light and
dark), screenshots each with headless Chrome, crops with Pillow, and writes
`frontend/screenshots/gallery/<row>--<variant>--<light|dark>.png` plus an
`index.html` contact sheet. Read the PNGs directly. Takes about a minute.

Rows and variants as of 2026-09-19:

| Row | Variants |
|---|---|
| fig-assumptions | one horizon five technologies, three horizons ten technologies, missing rows in the cost data, a heating study, an electrobiofuels study (the last two through `default_plan`) |
| fig-result | two scenarios six carriers, six scenarios twelve carriers, one scenario, energy with negative values |
| fig-cost-breakdown | two scenarios eight carriers, a CO2-price sweep (order kept, an export revenue below zero), eight scenarios with forty-six carriers, fourteen scenarios with long names (horizontal) |
| fig-cost-treemap | sector-coupled by carrier, the same by sector, one sector (flat), sixty carriers, costs and revenues (two titled panels) |
| fig-capacity-map | six country buses, thirty country buses, regions coloured by a metric, no coordinates |
| fig-energy-flows | nine nodes, twenty-five nodes with long names (curtailment leaving the renewables), heat supply only, aviation fuel only, a cycle (refused), one dominant link |
| fig-dispatch-weeks | one hourly week, a three-hourly year, an hourly year (refused), supply only |
| fig-conversion-graph | sector-coupled network, power and heat, one bus, no sectors given |
| fig-emission-pathways | Germany (a steady decline), Poland (a transition drop then a plateau), Türkiye (still rising); illustrative numbers |
| fig-duration-curves | one bus, four scenarios of one bus, thirty country buses, negative prices |
| fig-time-series | one bus one hourly week, three scenarios, five country buses, a year of daily means with the daily range, a scarcity spike and negative hours |
| fig-extra | heatmap with a visualMap, bar and line on two axes, scatter, pie |
| render-failures | no rows, unresolved dataset id |

Add a variant to the gallery whenever a shape is worth checking; it costs one
`_drawn(...)` line. The Figures tab of any project shows the same gallery
live. To see it in a browser without disturbing a running dev instance, start
a second one: `uv run pypsa-app --port 8010 --data-dir <scratch> --no-browser
<scratch-project-dir>` after `cd frontend/app && npx vite build`.

## Gates

```
uv run pytest tests/test_agent_figure_templates.py tests/test_agent_figure_gallery.py \
  tests/test_agent_assumptions_figure.py tests/test_agent_figure_spec.py \
  tests/test_agent_figures.py tests/test_agent_results_analyst.py
cd frontend/app && npx tsc -b && npm run lint && npm run test
pre-commit run --all-files && uv run mypy
```

Template tests assert option structure (axis types, sort order, heights,
palette), not pixels. Route and schema changes need `openapi.json` and
`schema.d.ts` regenerated (`scripts/dump_openapi.py`, then
`openapi-typescript`; needs a scratch TypeScript 5 install under TS 7).

## Known rough spots, in the order I would take them

1. Thirty buses on the map: pies overlap in the dense middle of Europe. Options:
   a smaller radius range, a jitter away from neighbours, or a `scatter`
   fallback past N buses.
2. The three-hourly year in `energy_balance` is a dense smear until zoomed.
   A default `dataZoom` window (one representative fortnight) with the slider
   showing the whole year would read better.
3. Sankey sink labels collide when many long names stack on the right.
   `height` grows with the node count (12 px per node past ten) but `nodeGap`
   is a fixed 10 px, and neither looks at how many sinks share a column.
4. Assumptions: a value spread inside one panel (nuclear at 10,000 EUR/kW
   beside solar at 480, H2 storage at 2 EUR/kWh beside batteries at 190)
   leaves slivers; a log axis past a 20x spread, or the value labels alone,
   is the open question. Eleven slots in one panel still break a long
   name mid-word ("Methanolisat ion" in the electrobiofuels variant).
5. Dark theme: colours are pypsa-eur's, tuned for white; a few light carriers
   (solar yellow, `#f0e442` in the palette) sit low-contrast on `#191919`.
6. Treemap names: the breadcrumb has no formatter hook in ECharts, so it
   shows raw ids (the root crumb is the series name). And pypsa-eur's
   prefixed heat ids (`urban decentral air heat pump`, `rural gas boiler`,
   `rural solar thermal`, ...) are missing from `pypsa-eur-style.json`, so a
   real sector-coupled cost treemap shows those raw until they are added to
   `scripts/gen_carrier_style.py`'s EXTRAS; the gallery uses the generic ids.

## Things a fresh session will otherwise rediscover the hard way

- Node 24 imports `.ts` with type stripping but not `.tsx`; keep anything the
  render script needs out of `.tsx`. JSON imports need `with { type: "json" }`.
- ECharts SSR needs `animation: false` or `renderToSVGString` never settles; the
  dark theme needs `import "echarts/theme/dark.js"` with the extension.
- Headless Chrome's `--window-size` includes about 88 px of browser UI; the
  script grows the window and crops.
- `registerMap` is global and permanent; never register a user-named map.
- A `visualMap` without `seriesIndex` recolours every series, pies included.
- `colorBy: "data"` on a treemap makes an uncoloured leaf take the theme
  palette by index, not its parent's fill; without it the leaf inherits the
  parent. A leaf's own `itemStyle.color` wins either way, and ECharts clamps
  a negative treemap value to zero without a word (hence the revenue panel).
- Templates emit ids; if a name shows raw in a PNG, the id is missing from
  `pypsa-eur-style.json`'s EXTRAS, not from the template.
- A category axis entry may be `{value, note: [ids]}` and a data item may
  carry `detail: "text"`; `bindFigure` renders both (label line, hover
  line). Keep axis labels plain text: a `rich` label switches off ECharts'
  width-based wrapping for the whole label.
- ECharts reports a tooltip's axis as `xAxis.category`, never bare
  `category`; test fixtures should use the real form.
- ECharts wraps labels only at spaces. The client's category formatter
  (`breakAtHyphens`) inserts a break after a hyphen when the word is wider
  than the label's `axisLabel.width`, so templates should always set that
  width from the slot.
- `make render-gallery` runs from the repo root (`make -C` from elsewhere).

## Open design item, deliberately deferred

specs.yaml is now in the analyst's prompt, so it knows the question, the
extraction quantity and the carriers. The next step, not yet taken, is a
typed chart plan the analyst returns before scripting (per anchor: quantity,
unit, carriers kept apart versus folded into "other", scenario), so the
specs-to-chart judgement is visible in the Context tab and testable in evals,
and so templates can take hints like a carrier subset. `request` is also
overloaded (both "the study's framing" and "one extra chart"); splitting it is
part of the same change.
