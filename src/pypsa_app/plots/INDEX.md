# Plot library — routed like topic cards, executed like extraction

Every figure the assistant shows comes from a card here. The agent's only
adaptation surface is `params` (schema-validated in-script; errors list the
legal values). Freehand plotting code is invalid the same way freehand config
edits are. QA: `uv run pytest tests/plots` renders every card against the QA
fixture network and checks each card's `meta.json` `numbers` against the pins
in `tests/fixtures/plots/expected/` — drift fails the suite; re-pin with
`PLOT_BLESS=1 uv run pytest tests/plots` after an INTENTIONAL data-path
change (aesthetic changes never need a re-pin; that is the point).

Invocation contract: a card is called by `plot_id` plus `params` — the
dispatch resolves `plot_id` to `pypsa_app.plots.cards.<plot_id>` and shells
out to it as `python -m pypsa_app.plots.cards.<plot_id> --network NC --source
JSON [--reference PATH|none] [--params JSON] [--basemaps DIR] --outdir DIR`
(the comparative cards take `--networks PATH,...` / `--sources JSON(list)` /
`--labels a,b` instead; `compare_runs` takes `--network-b`/`--source-b`
alongside `--network`/`--source`). The dispatch chooses which network(s) the
card reads and, for the single-network cards, whether a `--reference`
accompanies it — a card itself never resolves a model tree or a baseline
token, and never adds an absolute path to what it was given. Outputs: always
`figure.png` (matplotlib, house style), `figure.html` (self-contained,
interactive when the card provides a plotly rendering) and `meta.json`
(`plot_id`, effective `params`, `source` copied from the caller verbatim,
headline `numbers`, caption, created timestamp).

**House rule: every figure of a run network is presented in comparison to a
reference when the dispatch supplies one.** The bullet mark renders
natively wherever a card accepts `--reference`: filled bar = run, vertical
tick = baseline, signed delta labels. `lib.reference_note` skips the
comparison when the run's `--reference` solves a different planning horizon
or snapshot span than the run (a 2035 study against a 2050 network is a
cross-year contrast, not a delta) — the card notes the skip in its caption
rather than conflating the horizon change with the intervention. `--reference
none` (or omitting it) disables the comparison outright.

## House style (mandatory for every figure)

All looks live in `style.py` (direction "1c Ledger"; vendored design handoff)
and reach cards through `lib.py` — a new card that calls `lib.style()`,
`lib.carrier_colors()` and `lib.barh_vs()` / `lib.suptitle()` is on-house
automatically. Never hand-style a card — which forbids exactly two things:
mutating a library card in place, and emitting a modified script under the
card's own `plot_id`.

1. **Colors** — tech/carrier colors ALWAYS come from the semantic palette
   (`lib.carrier_colors` → `style.color_for`), never hardcoded and never
   from the model's tech_colors YAML. Families: wind=blues, solar=golds,
   hydro=teals, gas=umbers, heat=reds, electricity=ink navy, H2=plum,
   CO2=rose. New carriers: add a `(family, tint_step)` to `style.FAM` (a
   keyword fallback catches the rest).
2. **Names** — raw pypsa carrier names never surface in a figure: every
   label, legend and tick goes through `style.label_for` (`style.NICE`,
   seeded from pypsa-eur's plotting `nice_names` and extended for sector
   carriers; "urban central …" reads "district …"). Display-only:
   `meta.json` numbers ALWAYS keep the raw carrier names, so the mapping
   never moves a pin. `style.color_for` is also keyed on the RAW name — map
   for text, not for color lookups. Load-shedding pseudo-capacity
   (`lib.PSEUDO_CARRIERS`) never surfaces in ANY figure — capacity, energy,
   dispatch, assumptions alike; every reading filters it at the source.
3. **Comparisons** have exactly two marks. A run against its reference uses
   the bullet mark via `lib.barh_vs` (or `style.bullet_barh`): filled bar =
   run, vertical tick = baseline, signed deltas in `style.THEME["delta"]`,
   deltas below 0.75% of span skipped. A labelled SET of networks uses the
   stacked mark via `lib.stacked_vs` (or `style.stacked_bars`): one stacked
   bar per network, carriers as segments, bold total over each bar with the
   signed delta vs the first (reference) network. Never invent a third.
   Validation references (the `refs` param on the bar cards) are an
   **annotation**, not a comparison mark: external data points — a
   published statistic, a target — drawn as dashed red `style.THEME["ref"]`
   lines carrying their source text inline ("IEA 2023: 28.0"), only ever
   through `refs`/`style.ref_lines` (never freehand, never a legend entry,
   never a substitute for the bullet or stacked mark). Shape:
   `"refs": [{"value": 28, "label": "IEA 2023", "carrier": "onwind"}]` —
   with the scope key (`carrier` on the bar cards, `network` = a `--labels`
   value on the compare_* cards) the mark sits on that row/bar; without it
   the line spans the axis (totals). Values in the card's plotted unit; up
   to 5 per figure; a wrong carrier name errors listing the shown raw rows.
   Refs echo into meta.json `numbers.references`, so what was overlaid is
   provenance-recorded.
4. **Typography** — titles left-aligned, weight 600 (rcParams do this);
   multi-panel figures title through `lib.suptitle`. Font stack: Barlow →
   Source Sans 3 → DejaVu Sans.
5. **Axes** — no top/right/left spines, light grid behind data, one strong
   zero line (`style.THEME["zero"]`, 1.4pt). Value labels at bar tips beat
   legends; legends frameless.
6. **Maps** — never draw on a blank plane: ground with `style.draw_basemap`
   (cached Natural Earth layers, resolved from the `--basemaps` directory
   the dispatch passes — no runtime downloads: coastline, country borders
   drawn thicker than regional borders). Maps show TRANSMISSION-level nodes
   only (`lib.transmission_nodes`) — co-located distribution buses roll up
   to their node. Per-node capacity is the packed-blocks mark
   (`style.node_blocks` + `style.map_size_legend`): rectangles packed flush
   around the node via `pack_rect.py` (vendored), one per carrier, area
   proportional to GW, largest piece on the node. The model's own onshore
   regions (`lib.onshore_regions`, matched to the network by node names)
   overlay as thin dashed cells and set the map frame — the map shows what
   the model covers, not just where buses sit. Per-region quantities are
   the choropleth mark (`style.region_cmap` + `style.region_fill`): cells
   filled by a sequential ramp inside one semantic family, never a
   freehand colormap.
7. **Output** — PNG at 200 dpi (rcParams), white everywhere; titles inside
   the figure, long explanations in the caption.
8. **Taste overrides** go through `style.THEME` / `style.BASES` knobs before
   `style.apply()`, never call sites.

The pinned-numbers QA (`tests/plots/test_cards.py` vs
`tests/fixtures/plots/expected/`) is what keeps restyles honest: style
changes must not move a single number.

## Cards

Two series (ported from enderpearl's Final Checks / Results stages): the
**validation series** shows what will enter the optimiser before any compute
is spent; the **results series** shows what the solve did. All cards run on
any network; results cards need a solved one (they error honestly if not).

### Validation series — before the solve

| id | when_to_use | source | key params |
|----|-------------|--------|------------|
| `demand_validation` | **Mandatory before BUNDLE READY.** Show the total demand the study will optimize against — annual TWh + peak GW, per load carrier, with the bundle's agreed demand transformation overlaid. Re-render post-run against the run's network: intended vs realized demand exposes silent demand-side config failures. | one network | `scale` (float), `scale_label`, `title` |
| `demand_breakdown` | Composition of the demand: annual TWh/a per load carrier, bar. Pairs with demand_validation (which shows the time shape). | one network, optional reference | `min_twh`, `refs`, `title` |
| `capacity_mix` | "Here is your system today" during scoping; a run's optimized build-out after. Installed GW per carrier, bar chart. | one network, optional reference | `optimised` (bool), `top` (int), `sector` (power\|all), `refs`, `title` |
| `network_map` | The spatial skeleton, in three cuts via `layer`: `fleet` = carrier-split rectangles packed around each transmission node, area ∝ attached fleet GW (generators + storage + power-delivering links, distribution buses rolled up); `grid` = AC corridors (width ∝ s_nom) and DC dashed over uniform nodes (the layout the study runs on); `both` = the two together (the default; `numbers` are identical in all three, so the layer never moves a pin). When `optimised=true` each carrier rectangle carries a low-alpha grey inner rectangle flush in its corner, area ∝ the already-built share (`p_nom`/`p_nom_opt`, clipped to [0,1]) — the colored remainder is model **expansion**; `expansion_inset=false` disables the mark (like `layer`, it never moves a pin), and insets are omitted with a caption note when p_nom_opt is not distinct from p_nom (unsolved network). `optimised=false` reads `p_nom` — the wired-in **brownfield** view of the as-built fleet (no insets, no extra numbers). Top corridors + per-carrier GW in numbers; `optimised=true` adds `fleet_gw_brownfield_by_carrier`, `fleet_gw_expanded_by_carrier`, `fleet_gw_brownfield_total`, `fleet_gw_expanded_total`. | one network, optional reference | `layer` (fleet\|grid\|both), `optimised` (false = brownfield), `expansion_inset`, `top_corridors`, `title` |
| `assumptions` | The techno-economics the optimiser actually sees, per carrier: annualised capex, marginal cost, renewable CF ranges — the numbers the user signs off. Read from the network, so config overrides show. | one network, optional reference | `top`, `title` |

### Results series — after the solve

| id | when_to_use | source | key params |
|----|-------------|--------|------------|
| `energy_balance` | Who supplied / who consumed at a bus carrier (default AC), TWh/a, + supply / − withdrawal. | solved network, optional reference | `bus_carrier`, `min_twh`, `refs`, `title` |
| `dispatch` | How demand was met hour by hour: stacked generation by carrier + load line. Explains storage cycling, curtailment, peakers. | solved network, optional reference | `top`, `title` |
| `dispatch_weeks` | **The hourly texture of the result** (required in `## Results`): the full AC-bus balance — generators, storage discharge and power-delivering links read at their electricity port, withdrawals stacked down, load line dashed — zoomed to contrasting weeks auto-picked from the plotted network's load (heaviest vs lightest). Reading links matters: systems serving demand through CSP, battery or fuel-cell links look empty in a generators-only stack. A run renders its reference as a top row when one is supplied; a single network renders one row. Grids too coarse for weekly windows fall back to one full-span panel, stated in the caption. `windows` overrides the pick when named windows read better (dry vs wet season, a cold snap). | solved network, optional reference | `windows` (list of `{label, start}`), `days`, `top`, `title` |
| `marginal_prices` | What energy costs at the margin: snapshot-weighted mean nodal price per bus carrier, bar vs reference. Buses within a carrier weighted equally, NOT by demand. | solved network, optional reference | `max_carriers`, `title` |
| `price_duration` | How scarce the scarce hours are: price duration curve per bus carrier (default AC + H2) — the head is the scarcity hours, the tail the surplus (zero/negative-price) hours. Headline numbers carry the regime statistics: p95, zero-price share, share of hours at the ceiling. | solved network, optional reference | `carriers`, `title` |
| `price_heatmap` | The temporal shape of prices: hour-of-day × month heatmap of a bus carrier's nodal price — evening ramps, seasonal scarcity and solar zero-price blocks, the chronology `price_duration` destroys. With a reference, renders run and baseline side by side on one shared color scale. | solved network, optional reference | `bus_carrier`, `agg` (mean\|max), `title` |
| `merit_order` | **The supply stack at one moment**: every unit at the selected nodes sorted by marginal cost, block width = capacity available at the snapshot (GW, derated via p_max_pu unless `available=false`), colored by carrier, dashed line = the nodes' electricity load that hour — which plant sets the price and how much headroom sits behind it. Sector networks cost thermal links at (marginal cost + fuel-bus dual)/efficiency; storage shown at power capacity. `nodes` restricts to a judgement-picked subset of transmission nodes (boundary imports/exports excluded, stated); default snapshot = the subset's peak-load hour. Numbers carry the clearing unit (`clearing`) and the solved mean nodal price for cross-checking, plus `available_gw_by_carrier` and capacity-weighted `marginal_cost_eur_mwh_by_carrier`. With a reference, overlays it as a step outline. | solved network (renders on unsolved with nameplate/no-dual fallbacks), optional reference | `snapshot`, `nodes`, `available`, `ymax`, `title` |
| `system_cost` | Where the money goes: annualised capex+opex per carrier, objective alongside (brownfield gap stated). | solved network, optional reference | `top`, `refs`, `title` |
| `emissions` | CO2 emitted vs cap, shadow price, by-carrier split. Handles sector-coupled (co2 bus) and power-only (generator arithmetic) networks. | solved network, optional reference | `min_mt`, `refs`, `title` |
| `energy_flows` | **The whole-system picture**: Sankey of annual energy flows (TWh/a) — primary supply (fuels, renewables, storage inflow, heat-pump ambient gain) through the carrier hubs into final demand, all conversion/transmission/storage losses in one sink. Nodes are carriers, technologies are the ribbons; round-trip storage collapses to its cycle loss; non-energy (co2) buses excluded; energy consumed without an energy output (DAC) is its own demand sink, not a loss; realized dispatch, so curtailment is not shown. Works power-only and sector-coupled. A reference lands in numbers + caption only — there is no Sankey-shaped comparison mark; use `compare_runs` for a delta figure. | solved network, optional reference | `min_twh` (0 = auto-threshold), `title` |
| `flow_map` | **What moved between regions**: the transmission skeleton with two arrows per corridor, one per direction, thickness ∝ gross flow over the weighted year (measured at the sending end; an idle direction draws no arrow, an idle corridor stays a bare line). `carrier` switches the transport system — `elec` (AC lines + DC links, the default) or the `gas`/`H2` pipeline networks (TWh/a) and `co2` pipelines (Mt/a) of sector-coupled runs, arrows recolored by carrier family; pipeline endpoints land on their AC node via bus `location`, so every system draws on the same skeleton. Corridors are unordered node pairs — paired one-directional pipeline twins and parallel lines fold into one. `elec` renders honestly even on corridor-less networks; a pipeline system the network lacks errors with what IS present. Deltas: use a reference or `compare_runs`. | solved network, optional reference | `carrier` (elec\|gas\|H2\|co2), `top_flows`, `title` |
| `region_map` | **One quantity per region, spatially**: the model's onshore regions filled as a choropleth (sequential ramp in the quantity's semantic family, dashed cell outlines, node dots + value labels, colorbar). `quantity`: `price` = snapshot-weighted mean marginal price of `bus_carrier` buses rolled onto transmission nodes (regional electricity price by default; `bus_carrier: H2` = regional hydrogen price on sector networks), `demand` = annual TWh/a of all loads at the node, `fleet` = attached fleet GW. Errors honestly when regions cannot be matched (the choropleth IS the card), when duals are missing (price on unsolved), or when the priced carrier is absent/unmappable. Deltas: with a reference, renders baseline/run on one shared color scale. | solved network (price); any network (demand/fleet); optional reference | `quantity` (price\|demand\|fleet), `bus_carrier`, `optimised`, `title` |
| `compare_runs` | **The result figure** whenever the question is a delta (almost always): reference vs run per carrier, capacity or energy, with delta labels. | two networks: one reference, one run | `metric` (capacity\|energy), `label_a`, `label_b`, `top`, `title` |
| `pathway_expansion` | **The pathway figure** for multi-horizon (myopic) studies: per carrier one bar per planning horizon, carried capacity solid vs in-horizon new build hatched, and capacity retired since the previous horizon below the axis — total(h) = total(prev) − retired + built, read off one panel. | one or more horizon networks, ascending order | `top`, `sector`, `optimised`, `horizons` (filename-year override), `title` |
| `compare_scenarios` | **The variant-set figure** for multi-network problems (multi-scenario runs, or any labelled network set): grouped bars of one metric per carrier across every variant, deltas measured against the FIRST label (the reference). Labels default to `lib.default_label`'s `{stage}-{variant}--` artifact naming. | a labelled set of networks, first = reference | `metric` (capacity\|energy), `top`, `sector`, `optimised`, `title` |

### Comparative series — one stacked bar per network

The cards above read ONE network (optionally against a reference). When the
question is about a SET of networks — status quo vs two policy variants, a
scenario sweep, a sensitivity fan — reach for the comparative twin instead:
same quantity, same palette, but one stacked bar per network, so totals and
composition are compared on one panel. Segment ordering is shared across the
stacks (largest carrier anywhere at the bottom); everything past `top` folds
into `other`; deltas are measured against the FIRST network. The `refs`
validation overlay scopes by `"network"` here, matching the `--labels`
values (a scoped ref draws over that network's bar; unscoped spans the
panel).

Source: a labelled set of networks (first = reference the deltas are
measured against); no single-network `--reference` — the set IS the
comparison.

| id | when_to_use | key params |
|----|-------------|------------|
| `compare_capacity_mix` | Installed GW per carrier across the set: how much total build-out each network chose, and of what. | `optimised`, `top`, `sector`, `refs`, `title` |
| `compare_demand_breakdown` | Annual TWh/a per load carrier across the set — validation-time proof that each variant changed the ask by what it promised. | `min_twh`, `top`, `refs`, `title` |
| `compare_energy_balance` | Supply (up) vs withdrawal (down) at a bus carrier across the set: who replaced whom. Bar labels are the supply side (the stack sums to ~0). | `bus_carrier`, `min_twh`, `top`, `refs`, `title` |
| `compare_system_cost` | Annualised capex+opex per carrier across the set, each network's objective in the caption (brownfield gap stated). | `top`, `refs`, `title` |
| `compare_emissions` | MtCO2/a per carrier across the set, each network's own CO2 cap drawn as a tick over its bar (binding stated per network). | `min_mt`, `top`, `refs`, `title` |

Choosing between the multi-network cards: `compare_runs` for TWO networks
read per carrier (the delta figure); `compare_scenarios` for N variants read
per carrier (grouped bars — "which carrier moved"); the comparative series
for N networks read per network (stacked bars — "how the whole system
differs"). Time-series and price cards (`dispatch`, `marginal_prices`,
`price_duration`, `price_heatmap`, `merit_order`) and maps (`network_map`,
`flow_map`) have no comparative twin — they do not stack.

## Mandatory plots per checkpoint

Which figures a report must carry is part of the report contract, enforced
by the assistant's referee checks — the consultant self-checks before
presenting, and the checkpoint gates on it too. Extra figures the agent
chose to add do NOT satisfy a required slot, and a figure that was rendered
but never embedded does not count either: the checker joins each markdown
embed to its own sibling `meta.json`.

| checkpoint | required cards | requirement checked |
|------------|----------------|---------------------|
| `BUNDLE READY` | `assumptions`, `network_map` `layer=fleet`, `network_map` `layer=grid`, `demand_validation` | each embedded in `## Validation` and backed by a `meta.json` with that `plot_id` (and matching `params.layer`) |
| `SESSION COMPLETE` (pass verdict) | a card citing the run (`compare_runs` preferred for delta questions; `compare_scenarios` for variant sets), `network_map` `layer=fleet` `optimised=true` citing the run, `energy_flows` (any run — a reference-only render is the floor), `dispatch_weeks` citing the run | each embedded in `## Results` and matched against the report contract (plot_id, pinned params, run-citing source where required) |

Those four are the Validation floor, not its ceiling — add
`demand_breakdown`, `capacity_mix` or anything else that earns its place.
The Results section takes the whole results series (rendered against the
run's solved network) as evidence behind the numbers that answer the
question.

## Gaps

If no card fits what the conversation needs — or a card computes the right
thing but the user wants a different look — the plotter tool forks the
nearest card or writes an adhoc script, always under its own `adhoc_<slug>`
plot_id; `cards/` itself is never improvised on. Still note the gap (it
ranks the library's to-do list, same as knowledge gaps elsewhere): a fork
that keeps recurring is a card waiting to be written.

Known gap: the `refs` validation overlay covers the ten mix/balance/cost/
emissions bar cards; `marginal_prices`, `compare_runs`, `compare_scenarios`
and `pathway_expansion` do not take it yet (the first two would get it for
free via `barh_vs`; the last two draw bespoke bars).
