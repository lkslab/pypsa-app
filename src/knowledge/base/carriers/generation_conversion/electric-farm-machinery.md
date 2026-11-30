---
id: electric-farm-machinery
title: Electric farm machinery
summary: 'Electrifying diesel-driven agricultural machinery (tractors, pumps, farm
  motors) — shifting that final-energy demand from oil to electricity.

  '
when_to_use:
- electrify tractors / farm equipment
- electric agricultural machinery
- agriculture diesel to electricity
- reduce farm fuel use
- off-road / non-road machinery electrification
- share of electric vs oil farm machinery
- 'pypsa-eur carrier names: agriculture machinery electric, agriculture machinery
  oil'
- construction machinery electrification
- off-road vehicle electrification
- 'known in pypsa-eur as: agriculture machinery electric'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_agriculture; scripts/prepare_sector_network.py:agriculture
      machinery electric; scripts/build_energy_totals.py:total agriculture machinery;
      scripts/build_energy_totals.py:idees_per_country
  levers:
  - key: sector.agriculture_machinery_electric_share
    effect: Fraction of agriculture machinery final energy served electrically (year-dependent
      dict allowed). The primary electrification lever — the electric Load is this
      share x machinery energy / efficiency_gain.
    default: '0.5'
    provenance: config/config.default.yaml:agriculture_machinery_electric_share; scripts/prepare_sector_network.py:agriculture
      machinery electric
  - key: sector.agriculture_machinery_oil_share
    effect: Fraction served by oil/diesel (the residual). The oil Load books oil CO2
      to the atmosphere; drop toward 0 as the electric share rises.
    default: '0.5'
    provenance: config/config.default.yaml:agriculture_machinery_oil_share; scripts/prepare_sector_network.py:agriculture
      machinery oil
  - key: sector.agriculture_machinery_fuel_efficiency
    effect: Assumed drivetrain efficiency of oil machinery; numerator of the efficiency_gain
      applied to the electric Load.
    default: '0.7'
    provenance: config/config.default.yaml:agriculture_machinery_fuel_efficiency;
      scripts/prepare_sector_network.py:agriculture_machinery_fuel_efficiency
  - key: sector.agriculture_machinery_electric_efficiency
    effect: Assumed efficiency of electric machinery; denominator of the efficiency_gain,
      so higher values shrink the electricity a given machinery energy demand needs.
    default: '0.3'
    provenance: config/config.default.yaml:agriculture_machinery_electric_efficiency;
      scripts/prepare_sector_network.py:agriculture_machinery_electric_efficiency
  - key: sector.agriculture
    effect: Master switch for all agriculture loads (electricity, heat, machinery);
      false removes add_agriculture entirely.
    default: 'true'
    provenance: config/config.default.yaml:agriculture; scripts/prepare_sector_network.py:add_agriculture
  - key: sector.regional_oil_demand
    effect: true keeps the agriculture machinery oil Load regional (per node); false
      aggregates it to a single EU oil demand bus.
    default: 'true'
    provenance: config/config.default.yaml:regional_oil_demand; scripts/prepare_sector_network.py:agriculture
      machinery oil
  boundary:
  - variant: static electrification share of farm machinery
    rung: L1
    note: set sector.agriculture_machinery_electric_share and _oil_share (they should
      sum to 1) — the default is 50/50
  - variant: electrification pathway across planning horizons
    rung: L1
    note: 'give agriculture_machinery_electric_share / _oil_share year-keyed dicts
      (e.g. {2030: 0.2, 2050: 0.9}); get() picks the horizon value'
  - variant: fully electric or fully diesel machinery
    rung: L1
    note: electric_share 1.0 / oil_share 0.0 (or the reverse); the branch with share
      0 is skipped
  - variant: change the assumed electric vs diesel drivetrain efficiencies
    rung: L0
    note: agriculture_machinery_electric_efficiency / _fuel_efficiency set the efficiency_gain
      that scales the electric Load
  - variant: drop agriculture demand entirely
    rung: L0
    note: 'sector.agriculture: false'
  - variant: endogenous machinery fuel choice (model decides diesel vs electric on
      cost)
    rung: L5
    note: both branches are fixed Loads; a competition needs a machinery service bus
      fed by rival electric/oil Links (the land-transport EV/ICE structure is the
      nearest template, but it too is share-driven) — bespoke component logic
  - variant: flexible / time-varying electric machinery charging
    rung: L5
    note: the electric demand is a flat Load with no charger asset or profile; adding
      demand-response needs a new bus + store/link, not a config key
  - variant: construction / non-road machinery as its own demand
    rung: L5
    note: no such category in the energy-totals data or the network; needs new demand
      rows (build_energy_totals) plus new load logic in add_agriculture
  where:
  - change: machinery electric/oil split, efficiency gain, load creation
    anchor: scripts/prepare_sector_network.py::add_agriculture (rule compose_network,
      gated by sector.agriculture; reads the agriculture_machinery_* options)
    provenance: scripts/prepare_sector_network.py:add_agriculture
  - change: the machinery energy total this split is applied to
    anchor: scripts/build_energy_totals.py::idees_per_country ('total agriculture
      machinery' from IDEES AGR_fec rows), rule build_energy_totals
    provenance: scripts/build_energy_totals.py:idees_per_country; scripts/build_energy_totals.py:total
      agriculture machinery
  - change: endogenous fuel choice or flexible charging
    anchor: scripts/prepare_sector_network.py::add_land_transport (share/competition
      pattern to adapt) and ::add_agriculture
    provenance: scripts/prepare_sector_network.py:add_land_transport; scripts/prepare_sector_network.py:add_agriculture
  data_dependencies:
  - input: JRC-IDEES AGR_fec agriculture machinery rows (Motor drives, Farming machine
      drives, Pumping devices)
    required_for: the machinery energy baseline
    availability: retrieved/built by the workflow (rule build_energy_totals); IDEES
      covers EU countries, others filled from Eurostat FC_OTH_AF_E
  - input: population-weighted energy totals per node
    required_for: distributing the national machinery total to model nodes
    availability: built by the workflow (rule build_population_weighted_energy_totals)
  - input: oil cost row (CO2 intensity) + oil buses
    required_for: the machinery oil Load and its combustion CO2 Link
    availability: exists by default in sector runs
  - input: machinery share of farm energy for the target country
    required_for: a defensible electric_share value
    availability: user judgement — the model provides the machinery total but not
      an electrification pathway
---

## pypsa-eur

### Approach

Agriculture machinery is a first-class, tunable split — unlike the other agriculture end uses. In sector runs (sector.agriculture true) add_agriculture adds three demand blocks per node: an "agriculture electricity" Load on the AC bus, an "agriculture heat" Load on the services-rural-heat bus, and a machinery demand that IS split between electricity and oil by config shares. The machinery energy total ("total agriculture machinery", built by idees_per_country from the JRC-IDEES rows "Motor drives", "Farming machine drives (diesel oil and liquid biofuels)", "Pumping devices (diesel oil and liquid biofuels)") is multiplied by sector.agriculture_machinery_electric_ share to give an "agriculture machinery electric" Load on the AC bus, and by sector.agriculture_machinery_oil_share to give an "agriculture machinery oil" Load fed through an oil Link that books oil CO2 to "co2 atmosphere". The electric branch is scaled down by an efficiency gain = agriculture_machinery_fuel_efficiency / agriculture_machinery_ electric_efficiency (default 0.7/0.3 ≈ 2.33x), reflecting the higher efficiency of electric drivetrains. Both shares are year-dependent- capable dicts read through get(...investment_year), so an electrification pathway across horizons is expressed purely in config. Defaults are a static 50/50 electric/oil split.

### Mechanism

rule build_energy_totals (scripts/build_energy_totals.py: idees_per_country) extracts "total agriculture machinery" per country from JRC-IDEES (filled from Eurostat FC_OTH_AF_E for missing countries); rule build_population_weighted_energy_totals distributes it to nodes; rule compose_network runs add_agriculture (gated by sector.agriculture) which reads the four agriculture_machinery_* options and creates the electric Load, the oil Load and the oil combustion Link. All loads are flat (annual total / snapshot hours).

### Not covered

The electric-vs-oil split is EXOGENOUS, not optimised — both are fixed Loads sized by the config shares; the model never chooses diesel vs electric on cost (contrast land transport, which also uses fixed shares here, not an endogenous EV/ICE competition). Electric machinery is a plain inflexible Load on the AC bus — no dedicated machinery bus, no charging profile, no seasonality (flat annual profile), and no battery/charger asset. There is no construction / non-road-mobile-machinery category distinct from agriculture. The oil branch draws from the (optionally regional, sector. regional_oil_demand) oil buses; the electric branch does not carry the drivetrain-efficiency assumption anywhere except the one efficiency_gain ratio. If the two shares do not sum to 1 the model silently changes total machinery demand (only a warning is logged).
