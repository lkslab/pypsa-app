# Figures: how a results chart is made, and how to refine the look

Hand-off for a session whose job is to make the charts look better. Read this
first, then run the render loop below before touching anything.

## The pipeline in one paragraph

The consultant (chat model) calls `analyse_results(run_id, primary, request)`.
That spawns a nested LLM, the results analyst (`src/agent/results_analyst.py`),
with a fresh context: run id, primary scenario, an optional free-text request,
and the study framing rendered from `tracker.yaml` (question, extraction,
carriers, scenarios, emissions_target). The analyst writes pandas/pypsa scripts
and runs them in the checkout with `run_python`, reads the printed JSON, and
calls `draw_figure(kind, data, name, caption)`. That posts to
`POST /agent/figures/draw`, where a fixed backend template lays the chart out
as a `figure.json`, the validator checks it, and it is stored for the session.
The client binds the stored spec at render time: carrier colours, display names,
tooltips, the card height, and map registration. So there are three layers:

| Layer | Where | What decides |
|---|---|---|
| Extraction (LLM) | `src/agent/results_analyst.py` instructions, `run_python` | which numbers, which carriers, which scenario |
| Layout (fixed Python) | `src/pypsa_app/backend/services/agent/figure_templates.py` | axes, grids, stacking, sorting, heights, palette |
| Look (fixed TypeScript) | `frontend/app/src/components/chart/figure-spec.ts`, `house-style.ts`, `lib/registry/style.ts` | colours, names, tooltip text, fonts, background |

The analyst never writes an ECharts option for the standard charts. Only
`fig-extra` (a chart the user asked for that no template fits) is free-form,
written as a `figure.json` and attached with `attach_figure`; the guide it
follows is `src/agent/figure_guide.py`.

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

Kinds: `grouped_bars`, `stacked_bars`, `energy_balance`, `sankey`,
`capacity_map`, plus `assumptions` (called by `assumptions_figure.py`, not a
draw kind). `draw(kind, data)` dispatches; payloads are pydantic models in the
same module; a bad or undrawable payload raises `FigureTemplateError` (422,
message names the problem, e.g. the sankey cycle's nodes).

House style lives as module constants at the top of `figure_templates.py`:
legend top-left, scroll type, square icons; grid `containLabel` with fixed px
margins; `barMaxWidth` 40; `hideOverlap` labels; value axes named with the
unit; `SCENARIO_PALETTE` (Okabe-Ito order) as explicit `itemStyle.color` on
scenario and horizon series. Rules worth knowing before changing one:

- Labels are never rotated. Past 6 categories or an 18-character label, bars go
  horizontal, sorted by the first series, height growing with the count.
  Vertical category labels wrap (`overflow: "break"`).
- A vertical value axis' unit is rotated at the axis middle and the grid gets a
  44 px left margin for it (`containLabel` does not reserve room for names).
  Horizontal charts put the unit under the axis instead.
- Single-series bars use `colorBy: "data"` so each carrier gets its colour.
- `energy_balance` is the ECharts "area-rainfall" shape: two grids, supply
  stacked on grid 0, withdrawal stacked and `inverse` on grid 1, top x axis
  labels in the gap, linked axis pointer, slider plus inside dataZoom on both,
  time axis with a day/hour formatter. At most 4000 snapshots.
- `sankey` checks the graph is a DAG, orders sources left, reserves a right
  margin from the longest sink name.
- `capacity_map` merges the bundled Europe outline
  (`services/agent/basemaps/europe_countries.json`, built by
  `scripts/build_basemap.py`) with the study's regions into one map named
  `study`, frames `boundingCoords` on the buses, places one pie per bus with
  `coordinateSystem: "geo"` and a px radius `6 + 22 * sqrt(total / max)`, and
  pins any `visualMap` to the region series so it never recolours the pies.
  Without coordinates it falls back to `stacked_bars`.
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
  the tracker's `sectors` key settles (`all` means every one), the curated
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
  reads the tracker and the topic and carrier cards it names (trimmed:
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
tracker's `assumptions` entries (`"<technology> <parameter> <value> <unit>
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

Rows and variants as of 2026-09-17:

| Row | Variants |
|---|---|
| fig-assumptions | one horizon five technologies, three horizons ten technologies, missing rows in the cost data, a heating study, an electrobiofuels study (the last two through `default_plan`) |
| fig-result | two scenarios six carriers, six scenarios twelve carriers, one scenario, energy with negative values |
| fig-capacity-map | six country buses, thirty country buses, regions coloured by a metric, no coordinates |
| fig-energy-flows | nine nodes, twenty-five nodes with long names, one dominant link, a cycle (refused) |
| fig-dispatch-weeks | one hourly week, a three-hourly year, an hourly year (refused), supply only |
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
5. The tooltip takes the first value axis' name as the unit for every series
   (`unitFor` in `figure-spec.ts`), so on the energy balance a withdrawal row
   reads "Supply (GW)", and a two-axis fig-extra shows one unit for both.
   Resolving the series' own `yAxisIndex` fixes it.
6. Dark theme: colours are pypsa-eur's, tuned for white; a few light carriers
   (solar yellow, `#f0e442` in the palette) sit low-contrast on `#191919`.

## Things a fresh session will otherwise rediscover the hard way

- Node 24 imports `.ts` with type stripping but not `.tsx`; keep anything the
  render script needs out of `.tsx`. JSON imports need `with { type: "json" }`.
- ECharts SSR needs `animation: false` or `renderToSVGString` never settles; the
  dark theme needs `import "echarts/theme/dark.js"` with the extension.
- Headless Chrome's `--window-size` includes about 88 px of browser UI; the
  script grows the window and crops.
- `registerMap` is global and permanent; never register a user-named map.
- A `visualMap` without `seriesIndex` recolours every series, pies included.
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

The tracker is now in the analyst's prompt, so it knows the question, the
extraction quantity and the carriers. The next step, not yet taken, is a
typed chart plan the analyst returns before scripting (per anchor: quantity,
unit, carriers kept apart versus folded into "other", scenario), so the
tracker-to-chart judgement is visible in the Context tab and testable in evals,
and so templates can take hints like a carrier subset. `request` is also
overloaded (both "the study's framing" and "one extra chart"); splitting it is
part of the same change.
