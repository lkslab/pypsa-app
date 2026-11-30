---
id: oil-power-plants
title: Oil power plants
summary: 'Oil-fired power stations (diesel/HFO steam and engine plants) as dispatchable
  thermal generators — the existing fleet, optional expansion, and their fate in sector-coupled
  runs.

  '
when_to_use:
- add oil power plants
- diesel generators / HFO plants
- oil-fired generation
- remove oil plants / oil phase-out
- oil fuel price for power
- existing oil fleet
- backup diesel capacity
- 'pypsa-eur carrier name: oil'
- diesel generators / diesel power plants
- HFO plants / heavy fuel oil power stations
- oil-fired power plants
- phase out oil generation / retire diesel plants
- island grid running on diesel
- backup gensets / emergency generators
- fuel oil electricity generation
- replace diesel with solar and storage
- petroleum products in the power mix
- expensive thermal generation in small grids
- 'known in pypsa-eur as: oil'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:attach_conventional_generators; scripts/prepare_sector_network.py:add_generation;
      scripts/prepare_sector_network.py:define_spatial; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear;
      scripts/add_electricity.py:SECTOR_CARRIERS
  levers:
  - key: electricity.conventional_carriers
    effect: Include/exclude the existing oil fleet (remove 'oil' to drop it).
    default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.extendable_carriers.Generator
    effect: 'Add ''oil'' to allow oil-fired expansion (default: not extendable).'
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
      CCGT]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.powerplants_filter
    effect: DateIn/DateOut query — retire or exclude oil units by year.
    default: (DateOut > 2025 or DateOut != DateOut) and (DateIn < 2026 or DateIn !=
      DateIn)
    provenance: config/config.default.yaml:powerplants_filter; scripts/build_powerplants.py:add_custom_powerplants
  - key: sector.conventional_generation
    effect: 'Add ''oil: oil'' to restore oil power in overnight sector runs (extendable
      Links at every node from the EU oil bus).'
    default: '{OCGT: gas, CCGT: gas} — no oil entry'
    provenance: config/config.default.yaml:conventional_generation; scripts/prepare_sector_network.py:add_generation
  - key: existing_capacities.conventional_carriers
    effect: Keeps 'oil' in the myopic brownfield carry-over — existing oil plants
      appear in myopic sector runs with age-based retirement.
    default: '[lignite, coal, oil, uranium]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - key: sector.fossil_fuels
    effect: false removes the fossil oil supply generator on the EU oil bus — any
      oil plants then run on Fischer-Tropsch synfuel, bioliquids or imports only.
    default: 'true'
    provenance: config/config.default.yaml:fossil_fuels; scripts/prepare_sector_network.py:add_carrier_buses
  - key: costs.overwrites
    effect: Override the oil fuel price / plant efficiency / VOM in prepare_costs
      (deprecated config route; prefer data/custom_costs.csv via costs.custom_cost_fn).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  - key: electricity.custom_powerplants
    effect: Inject user oil plant rows from data/custom_powerplants.csv (e.g. island
      diesel plants missing from powerplantmatching).
    default: 'false'
    provenance: config/config.default.yaml:custom_powerplants; scripts/build_powerplants.py:add_custom_powerplants
  boundary:
  - variant: run with the existing oil fleet (electricity workflow)
    rung: L0
    note: default — 'oil' in electricity.conventional_carriers
  - variant: oil phase-out
    rung: L1
    note: remove 'oil' from electricity.conventional_carriers and existing_capacities.conventional_carriers;
      overnight sector runs have no oil power anyway
  - variant: allow new oil-fired build
    rung: L1
    note: add 'oil' to electricity.extendable_carriers.Generator (candidates only
      at existing oil buses) — greenfield everywhere needs everywhere_powerplants
      or the sector route
  - variant: oil power in an overnight sector run
    rung: L1
    note: 'add ''oil: oil'' to sector.conventional_generation — note fuel then shares
      the EU oil bus with synfuels and demand sectors'
  - variant: cap national oil capacity
    rung: L1
    note: 'solving.constraints.CCL: true + oil rows in data/agg_p_nom_minmax.csv (add_CCL_constraints)'
  - variant: change oil fuel price or plant efficiency
    rung: L1
    note: 'costs.overwrites {fuel: {oil: ...}} or data/custom_costs.csv (L3); in sector
      runs the supply generator price is costs.at oil fuel via add_carrier_buses'
  - variant: add a specific (island/backup) diesel plant
    rung: L3
    note: 'row in data/custom_powerplants.csv (Fueltype Oil) + electricity.custom_powerplants:
      true'
  - variant: unit commitment for oil plants
    rung: L3
    note: 'conventional.unit_commitment: true only covers carriers with a column in
      data/unit_commitment.csv — add an ''oil'' column there'
  - variant: regionalised oil fuel supply for power plants
    rung: L5
    note: spatial.oil.nodes is hardwired to a single EU bus in define_spatial; per-node
      oil supply means reworking that namespace and every oil consumer
  - variant: oil plant with carbon capture
    rung: L5
    note: 'no oil CC link anywhere; new link logic (pattern: the coal CC block in
      add_h2_gas_infrastructure) plus cost data needed'
  where:
  - change: fleet attachment and (optional) extendable oil candidates
    anchor: scripts/add_electricity.py::attach_conventional_generators (called from
      rule compose_network)
    provenance: scripts/add_electricity.py:attach_conventional_generators; rules/compose.smk:compose_network
  - change: sector oil generation links (opt-in via conventional_generation)
    anchor: scripts/prepare_sector_network.py::add_generation
    provenance: scripts/prepare_sector_network.py:add_generation
  - change: EU oil bus, supply generator, store, refining emissions
    anchor: scripts/prepare_sector_network.py::add_carrier_buses and ::define_spatial
      (spatial.oil)
    provenance: scripts/prepare_sector_network.py:add_carrier_buses; scripts/prepare_sector_network.py:define_spatial
  - change: myopic brownfield oil fleet
    anchor: scripts/add_existing_baseyear.py::add_power_capacities_installed_before_baseyear
    provenance: scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - change: custom oil plants / fleet filtering
    anchor: scripts/build_powerplants.py::add_custom_powerplants (rule build_powerplants)
    provenance: scripts/build_powerplants.py:add_custom_powerplants; rules/build_electricity.smk:build_powerplants
  data_dependencies:
  - input: powerplantmatching database (fueltype Oil)
    required_for: existing fleet; myopic brownfield
    availability: retrieved by the workflow; European coverage decent but small peakers/backup
      units often missing — use custom_powerplants.csv
  - input: cost row 'oil' (fuel price, CO2 intensity) and an oil plant technology
      row for efficiency/VOM
    required_for: oil plant economics
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: data/custom_powerplants.csv
    required_for: user-added oil/diesel plants
    availability: template exists by default; rows user-authored
  - input: EU oil bus with fossil supply (add_carrier_buses)
    required_for: sector-run oil plant fuel
    availability: exists by default in sector runs while sector.fossil_fuels is true
---

## pypsa-eur

### Approach

Electricity workflow: "oil" is in electricity.conventional_carriers, so the existing oil fleet from powerplantmatching (rule build_powerplants) is attached by attach_conventional_generators as non-extendable Generators (p_nom_min = p_nom), with marginal cost = VOM + fuel/efficiency and CO2 emissions from the "oil" cost row (add_co2_emissions). Myopic/perfect-foresight sector runs: the existing oil fleet is rebuilt by add_existing_baseyear as oil->AC Links with build_year and lifetime ("Oil" fueltype maps to the "oil" carrier, drawing from the EU oil bus; existing_capacities.conventional_carriers includes oil), so it retires by age. The oil fuel itself is a first-class carrier in sector runs: a single "EU oil" bus with extendable supply generator, store, and optionally a refining step with process emissions (industry.oil_refining_emissions) — see the fossil-fuel-supply carrier card.

### Mechanism

rule build_powerplants -> rule compose_network, which calls add_electricity.py (attach_conventional_generators; costs from rule process_cost_data). Sector overnight: add_electricity skips oil generators in sector runs (oil is in SECTOR_CARRIERS) and sector.conventional_generation has no oil entry by default — so overnight sector runs contain NO oil power. Adding "oil: oil" to sector.conventional_generation makes add_generation create extendable oil->AC Links at every node, bus0 = "EU oil" (define_spatial keeps spatial.oil.nodes EU-level regardless of sector.regional_oil_demand, which only regionalises demand carriers like naphtha/kerosene/shipping oil).

### Not covered

No oil expansion in the default electricity workflow ('oil' is not in electricity.extendable_carriers.Generator; adding it places candidates only at buses with existing oil plants — electricity. everywhere_powerplants has no obvious oil fueltype convention in the default data, so check the powerplantmatching fueltype string when using it). No unit commitment data for oil (data/unit_commitment.csv has no oil column — adding one is a data edit). No dynamic monthly oil price in the electricity workflow fallback beyond what build_fossil_fuel_prices provides for mapped carriers; verify the oil column exists in monthly_fuel_price.csv before relying on conventional.dynamic_fuel_price for oil. No oil CC, no oil CHP by default (an "oil" entry in sector.chp.fuel would create an "urban central oil CHP" Link but priced with gas CHP cost rows — see combined-heat-and-power carrier card). In sector runs the oil consumed by re-added oil plants competes with Fischer-Tropsch synfuel and green oil imports on the same EU oil bus — there is no dedicated fossil-only power fuel.
