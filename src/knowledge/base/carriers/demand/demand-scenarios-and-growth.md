---
id: demand-scenarios-and-growth
title: Demand scenarios & growth scaling machinery
summary: How annual sectoral energy demand is projected from a historical base year
  to future planning horizons and varied across named scenarios — the growth-factor,
  efficiency and fuel/technology-share machinery.
when_to_use:
- demand growth to 2030 / 2050
- demand scenarios (business as usual, net zero, ambitious)
- increase future electricity or energy demand
- CAGR / growth rate assumptions
- EV / hydrogen shipping uptake shares per year
- what does the AB / BU / NZ demand wildcard mean
- efficiency improvement assumptions
- how does demand change between planning horizons
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: rules/build_sector.smk:rule build_energy_totals ; scripts/build_energy_totals.py:idees_per_country
      ; scripts/_helpers.py:def get(item, investment_year=None) ; scripts/build_industrial_production_per_country_tomorrow.py:St_primary_fraction
  levers:
  - key: energy.energy_totals_year
    effect: Which historical year of the multi-year energy-totals table anchors sectoral
      demand (2013-2023 from JRC-IDEES/eurostat).
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year ; scripts/build_population_weighted_energy_totals.py:energy_totals_year
  - key: planning_horizons
    effect: Investment years; the key against which all per-year sector/industry dicts
      are resolved via get().
    default: '[2050]'
    provenance: config/config.default.yaml:planning_horizons ; scripts/_helpers.py:investment_year
  - key: sector.land_transport_electric_share
    effect: 'EV share of land transport keyed by year {2020: 0 ... 2050: 1}; the canonical
      example of the per-year dict mechanism (add_land_transport).'
    default: '{2020: 0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1}'
    provenance: config/config.default.yaml:land_transport_electric_share ; scripts/prepare_sector_network.py:def
      add_land_transport
  - key: sector.shipping_hydrogen_share
    effect: Year-keyed hydrogen share of shipping energy (all-zero by default; methanol/oil
      shares carry the default fleet).
    default: '{2020: 0, ..., 2050: 0}'
    provenance: config/config.default.yaml:shipping_hydrogen_share ; scripts/prepare_sector_network.py:shipping_hydrogen_share
  - key: industry.St_primary_fraction
    effect: Year-keyed share of primary steel production — the industry-side scenario
      dial scaling process demand between routes.
    default: '{2020: 0.6, 2025: 0.55, 2030: 0.5, 2035: 0.45, 2040: 0.4, 2045: 0.35,
      2050: 0.3}'
    provenance: config/config.default.yaml:St_primary_fraction ; scripts/build_industrial_production_per_country_tomorrow.py:st_primary_fraction
  - key: run.scenarios.enable
    effect: Activates multi-scenario runs where each named scenario in the scenarios
      file overrides arbitrary config keys (the eur way to express demand scenarios).
    default: 'false'
    provenance: config/config.default.yaml:scenarios ; Snakefile:rule create_scenarios
  boundary:
  - variant: Change technology-uptake trajectory (EVs, H2 shipping, steel routes)
    rung: L0
    note: Edit the year-keyed dicts; get() clamps outside the given range.
  - variant: Define named demand scenarios (high/low demand)
    rung: L1
    note: run.scenarios.enable + scenarios file entries overriding e.g. load.scaling_factor
      and the sector dicts per scenario name.
  - variant: Use a different historical base year
    rung: L0
    note: energy.energy_totals_year (within years covered by JRC-IDEES/eurostat retrievals).
  - variant: Absolute demand growth (e.g. +30% residential energy by 2050)
    rung: L2
    note: 'No growth-factor hook on energy totals; smallest change is scaling in build_energy_totals.py
      outputs or a patch between build_energy_totals and build_population_weighted_energy_totals
      (data-only alternative: edit resources/energy_totals.csv = L3).'
  - variant: Country-specific uptake shares
    rung: L2
    note: get() returns one scalar per year for all countries; add_land_transport
      would need per-country share logic.
  - variant: New scenario dimension with its own wildcard (earth-style demand tags)
    rung: L4
    note: Needs a new wildcard through the sector rules; the supported route is run.scenarios
      config overrides instead.
  where:
  - change: Year-keyed dict resolution
    anchor: scripts/_helpers.py function get(item, investment_year)
    provenance: scripts/_helpers.py:investment_year
  - change: Historical energy totals compilation
    anchor: scripts/build_energy_totals.py (rule build_energy_totals; JRC-IDEES +
      eurostat + Swiss)
    provenance: scripts/build_energy_totals.py:def build_energy_totals
  - change: Industry production pathway
    anchor: scripts/build_industrial_production_per_country_tomorrow.py (keys St_primary_fraction,
      DRI_fraction, ...)
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:investment_year
  - change: Scenario override plumbing
    anchor: Snakefile rule create_scenarios + config/scenarios.template.yaml + run.scenarios
    provenance: Snakefile:rule create_scenarios
  data_dependencies:
  - input: JRC-IDEES country workbooks, eurostat energy balances, Swiss energy balances
    required_for: Multi-year energy totals table
    availability: exists by default (retrieve rules); Europe-only
  - input: config scenarios file (config/scenarios.yaml from the template)
    required_for: run.scenarios multi-scenario demand studies
    availability: template shipped; concrete file user-supplied
  demand_dimensions:
    driver: Historical statistics (JRC-IDEES/eurostat/Swiss) frozen at energy.energy_totals_year
    spatial: Country level here; nodal keys downstream
    temporal: Annual totals; profiles downstream
    scenario: Per-year config dicts resolved by get() against the planning_horizons
      list; named scenarios via run.scenarios config overrides — no growth-factor
      machinery
---

## pypsa-eur

### Approach

Rule build_energy_totals compiles historical country energy balances per year from JRC-IDEES (idees_per_country), eurostat balances and Swiss statistics into a (country, year) table; energy.energy_totals_year (default 2023) selects the base year wherever a single year is needed (population weighting, shipping, transport data). Future change is NOT modelled by growth factors: totals stay at the base-year level, and the scenario dimension enters through per-year config dicts resolved against the planning_horizons list (one compose_network run per horizon) by the helper get(item, investment_year) — e.g. sector.land_transport_electric_share {2020: 0, ..., 2050: 1} in add_land_transport, shipping shares, and industry transformation keys like industry.St_primary_fraction consumed by build_industrial_production_per_country_tomorrow. Whole alternative scenario sets are expressed as config overrides via run.scenarios.enable + a scenarios file (rule create_scenarios / config/scenarios.template.yaml).

### Mechanism

get() picks the dict entry matching the investment year (clamping to min/max keys with a warning). Myopic/perfect-foresight pathways re-resolve these dicts at every horizon, so the "scenario" is the trajectory of year-keyed shares; there is no named demand-scenario wildcard like pypsa-earth's AB/NZ tags.

### Not covered

No demand-growth CAGR machinery — absolute sectoral activity (passenger-km, tonnes steel, residential floor area) is frozen at base-year statistics; scaling total demand up for a growth story requires editing the energy_totals resource or config overrides per scenario; no per-country technology-share differentiation (dicts are Europe-wide).
