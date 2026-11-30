---
id: agriculture-machinery-demand
title: Agricultural machinery demand (tractors, field machinery)
summary: 'Energy demand of mobile agricultural machinery (tractors, harvesters, pumps''
  motive power) and its electrification pathway, as distinct from stationary agricultural
  electricity and heat use.

  '
when_to_use:
- electrify tractors / farm machinery
- agricultural diesel for machinery
- electric farm equipment share
- machinery fuel efficiency in agriculture
- split machinery from other agriculture energy
- off-road vehicle energy demand in farming
- 'known in pypsa-eur as: agriculture machinery oil'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_agriculture;scripts/build_energy_totals.py:total
      agriculture machinery
  levers:
  - key: sector.agriculture_machinery_electric_share
    effect: 'Electric share of machinery energy per investment year (scalar or {year:
      share} dict via get()).'
    default: '0.5'
    provenance: config/config.default.yaml:agriculture_machinery_electric_share;scripts/prepare_sector_network.py:agriculture_machinery_electric_share
  - key: sector.agriculture_machinery_oil_share
    effect: Oil share of machinery energy; electric+oil != 1 scales total machinery
      demand.
    default: '0.5'
    provenance: config/config.default.yaml:agriculture_machinery_oil_share;scripts/prepare_sector_network.py:agriculture_machinery_oil_share
  - key: sector.agriculture_machinery_fuel_efficiency
    effect: Efficiency of fuel machinery; with electric_efficiency defines the conversion
      gain applied to the electric share.
    default: '0.7'
    provenance: config/config.default.yaml:agriculture_machinery_fuel_efficiency;scripts/prepare_sector_network.py:agriculture_machinery_fuel_efficiency
  - key: sector.agriculture_machinery_electric_efficiency
    effect: Efficiency of electric machinery (electric demand = share/(fuel_eff/elec_eff)
      * energy).
    default: '0.3'
    provenance: config/config.default.yaml:agriculture_machinery_electric_efficiency;scripts/prepare_sector_network.py:agriculture_machinery_electric_efficiency
  - key: sector.regional_oil_demand
    effect: Regional vs single EU bus for the machinery-oil load.
    default: 'true'
    provenance: config/config.default.yaml:regional_oil_demand;scripts/prepare_sector_network.py:regional_oil_demand
  - key: sector.agriculture
    effect: Parent toggle — machinery loads exist only when the agriculture block
      runs.
    default: 'true'
    provenance: config/config.default.yaml:agriculture;scripts/prepare_sector_network.py:add_agriculture
  boundary:
  - variant: electrify machinery on a year-by-year pathway
    rung: L0
    note: Turn the two share keys into per-year dicts (get() resolves the investment
      year).
  - variant: scale machinery demand
    rung: L1
    note: Let electric+oil shares sum != 1 (warned but accepted as 'increased or decreased
      demand assumptions').
  - variant: seasonal machinery profile (sowing/harvest)
    rung: L2
    note: Static p_set in add_agriculture; replace with a time series.
  - variant: per-country machinery electrification
    rung: L2
    note: Shares are read once globally in add_agriculture; making them per-country
      is a localised edit.
  - variant: hydrogen machinery
    rung: L5
    note: No carrier or option; new logic required.
  where:
  - change: machinery split, efficiencies and loads
    anchor: scripts/prepare_sector_network.py:add_agriculture (machinery section)
    provenance: scripts/prepare_sector_network.py:add_agriculture
  - change: machinery energy pool
    anchor: scripts/build_energy_totals.py ('total agriculture machinery', rule build_energy_totals)
    provenance: scripts/build_energy_totals.py:total agriculture machinery;rules/build_sector.smk:rule
      build_energy_totals
  data_dependencies:
  - input: JRC-IDEES agriculture machinery rows (energy_totals.csv 'total agriculture
      machinery')
    required_for: machinery demand level
    availability: must be built (Europe only; non-IDEES countries filled by average
      shares)
  - input: pop_weighted_energy_totals.csv
    required_for: nodal allocation
    availability: must be built
  - input: oil supply chain buses (spatial.oil)
    required_for: machinery oil share
    availability: exists by default in sector networks
  demand_dimensions:
    driver: Country 'total agriculture machinery' energy from JRC-IDEES
    spatial: Population-weighted energy totals per clustered region
    temporal: Annual-constant static p_set
    scenario: Per-year share dicts via get(); efficiency-gain conversion on the electric
      share; shares summing !=1 scale demand
---

## pypsa-eur

### Approach

A distinct machinery energy pool ('total agriculture machinery' from JRC-IDEES) split per investment year into an 'agriculture machinery electric' load on AC buses (divided by the fuel/electric efficiency gain) and an 'agriculture machinery oil' load on dedicated oil-demand buses with CO2 booked on the supply link.

### Mechanism

build_energy_totals.py builds 'total agriculture machinery' from JRC-IDEES rows (gaps for non-IDEES countries filled from eurostat 'total agriculture' using average IDEES sub-shares). add_agriculture in scripts/prepare_sector_network.py applies get(agriculture_machinery_electric_share / oil_share, investment_year); electric demand = share / (agriculture_machinery_fuel_efficiency / agriculture_machinery_electric_efficiency) * energy / nhours; oil demand goes to spatial.oil.agriculture_machinery buses (regional per regional_oil_demand). Shares summing != 1 are allowed and act as machinery-demand scaling (logged warning).

### Not covered

No hydrogen/biomethane machinery option; flat profile (no field-season shape); machinery allocation follows population, not cropland; shares are global (no per-country machinery electrification).
