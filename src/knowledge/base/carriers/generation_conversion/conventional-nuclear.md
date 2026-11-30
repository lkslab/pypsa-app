---
id: conventional-nuclear
title: Conventional nuclear
summary: 'Large-scale nuclear power stations as dispatchable low-carbon thermal generators,
  with an existing fleet, optional expansion, availability derating and phase-out
  handling.

  '
when_to_use:
- add nuclear power
- model existing nuclear plants
- nuclear capacity expansion / new nuclear build
- remove nuclear / nuclear phase-out
- nuclear availability factors / outages
- limit or force nuclear capacity per country
- atomic energy in the power mix
- nuclear ramping / minimum load / unit commitment
- uranium fuel for nuclear
- 'pypsa-eur carrier names: nuclear, uranium'
- limit nuclear availability or capacity per country
- nuclear load factors / availability
- pink hydrogen from nuclear
- 'known in pypsa-eur as: Nuclear, Nuclear marginal, nuclear, uranium'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:attach_conventional_generators; config/config.default.yaml:nuclear;
      scripts/add_electricity.py:SECTOR_CARRIERS; scripts/prepare_sector_network.py:add_carrier_buses;
      scripts/add_existing_baseyear.py:rename_fuel; scripts/prepare_perfect_foresight.py:apply_phase_outs
  levers:
  - key: electricity.conventional_carriers
    effect: Include/exclude the existing nuclear fleet (remove 'nuclear' to phase
      out existing plants in the electricity workflow and in overnight sector runs).
    default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.extendable_carriers.Generator
    effect: Add 'nuclear' to allow capacity expansion; candidates only at buses with
      existing nuclear plants unless everywhere_powerplants is used.
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
      CCGT]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.everywhere_powerplants
    effect: '[''Nuclear''] places zero-capacity nuclear plants at ALL substations
      (add_everywhere_powerplants) — greenfield expansion candidates at every bus
      when combined with extendable_carriers.'
    default: '[] (empty)'
    provenance: config/config.default.yaml:everywhere_powerplants; scripts/build_powerplants.py:add_everywhere_powerplants
  - key: conventional.nuclear.p_max_pu
    effect: 'Availability derating: a path starting ''data/'' becomes a per-country
      per-year CSV input (default IAEA-style factors); a plain number instead applies
      one static p_max_pu to all nuclear generators.'
    default: data/nuclear_p_max_pu.csv
    provenance: config/config.default.yaml:nuclear; scripts/add_electricity.py:attach_conventional_generators
  - key: conventional.unit_commitment
    effect: true attaches committable attributes (ramp limits, min up/down time, start-up
      cost, p_min_pu) to nuclear (and OCGT/CCGT/coal/lignite) from data/unit_commitment.csv;
      solved as linearized UC.
    default: 'false'
    provenance: config/config.default.yaml:unit_commitment; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.powerplants_filter
    effect: Pandas query on DateIn/DateOut — retire or exclude nuclear units by commissioning/retirement
      year (the config-level phase-out knob for the static fleet).
    default: (DateOut > 2025 or DateOut != DateOut) and (DateIn < 2026 or DateIn !=
      DateIn)
    provenance: config/config.default.yaml:powerplants_filter; scripts/build_powerplants.py:add_custom_powerplants
  - key: electricity.custom_powerplants
    effect: Pandas query (or true) to inject rows from data/custom_powerplants.csv
      (Fueltype Nuclear) — e.g. planned or under-construction reactors.
    default: 'false'
    provenance: config/config.default.yaml:custom_powerplants; scripts/build_powerplants.py:add_custom_powerplants
  - key: solving.constraints.CCL
    effect: true activates per-country per-carrier capacity min/max from data/agg_p_nom_minmax.csv
      (solving.agg_p_nom_limits.file) — the hook for national nuclear build caps/floors
      on extendable nuclear.
    default: 'false'
    provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
  - key: costs.overwrites
    effect: 'Per-technology overwrites of investment/lifetime/FOM/VOM/efficiency/fuel
      applied in prepare_costs (e.g. {investment: {nuclear: 6000}}); deprecated in
      favour of data/custom_costs.csv (costs.custom_cost_fn).'
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  - key: existing_capacities.conventional_carriers
    effect: 'Myopic/perfect: ''uranium'' in this list makes prepare_sector_network
      create the EU uranium bus/store that the brownfield nuclear Links of add_existing_baseyear
      draw from.'
    default: '[lignite, coal, oil, uranium]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/prepare_sector_network.py:add_carrier_buses
  - key: sector.conventional_generation
    effect: 'Sector runs: adding ''nuclear: uranium'' makes add_generation create
      extendable nuclear Links at every node from the EU uranium bus, which add_carrier_buses
      feeds with a priced uranium Generator.'
    default: '{OCGT: gas, CCGT: gas} — no nuclear entry'
    provenance: config/config.default.yaml:conventional_generation; scripts/prepare_sector_network.py:add_generation
  boundary:
  - variant: run with the existing nuclear fleet incl. country availability derating
    rung: L0
    note: default — nuclear in conventional_carriers, derating CSV wired via conventional.nuclear.p_max_pu
  - variant: nuclear phase-out
    rung: L1
    note: remove 'nuclear' from electricity.conventional_carriers (also covers overnight
      sector runs); for myopic/perfect sector runs the brownfield Links come from
      add_existing_baseyear, so also filter Nuclear out of the powerplants (electricity.powerplants_filter)
  - variant: new nuclear build at existing sites
    rung: L1
    note: add 'nuclear' to electricity.extendable_carriers.Generator
  - variant: greenfield nuclear candidates at every bus
    rung: L1
    note: 'electricity.everywhere_powerplants: [''Nuclear''] + ''nuclear'' in extendable_carriers.Generator
      (zero-capacity plants seeded at all substations by add_everywhere_powerplants)'
  - variant: single availability factor instead of the per-country CSV
    rung: L1
    note: set conventional.nuclear.p_max_pu to a number; any generator attribute can
      be set the same way (the conventional_params block applies attributes per carrier)
  - variant: change per-country availability factors
    rung: L3
    note: edit data/nuclear_p_max_pu.csv (country rows, year columns; the column matching
      the first snapshot year is used, else the last)
  - variant: cap or force nuclear capacity per country
    rung: L1
    note: 'solving.constraints.CCL: true + rows for carrier nuclear in data/agg_p_nom_minmax.csv'
  - variant: unit commitment (min load, ramping, start-up cost)
    rung: L0
    note: 'conventional.unit_commitment: true — nuclear column in data/unit_commitment.csv;
      edit that CSV for different values (L3)'
  - variant: add a planned/under-construction reactor
    rung: L3
    note: 'row in data/custom_powerplants.csv (Fueltype Nuclear) + electricity.custom_powerplants:
      true'
  - variant: greenfield nuclear in sector runs (extendable Link from uranium)
    rung: L1
    note: 'sector.conventional_generation: add ''nuclear: uranium'' (spatial.uranium
      exists, cost rows nuclear/uranium exist, add_carrier_buses adds the priced uranium
      supply Generator)'
  - variant: change the national phase-out years (perfect foresight)
    rung: L1
    note: edit the existing_capacities.phase_outs list ({carriers, countries, year}
      rows); applied by apply_phase_outs only when foresight is perfect — overnight
      and myopic runs ignore it
  - variant: time-varying outage schedules per plant
    rung: L5
    note: no outage-profile machinery; the derating hook is static per country — a
      p_max_pu time series would need bespoke code in attach_conventional_generators
      plus data
  - variant: override nuclear cost/efficiency assumptions
    rung: L1
    note: costs.overwrites (config, deprecated) or a row in data/custom_costs.csv
      (costs.custom_cost_fn)
  where:
  - change: fleet attachment + extendable candidates + per-country p_max_pu derating
      + UC attributes
    anchor: scripts/add_electricity.py::attach_conventional_generators (called from
      rule compose_network; conventional_params/conventional_inputs from the conventional
      config block and input_conventional in rules/build_electricity.smk)
    provenance: scripts/add_electricity.py:attach_conventional_generators; rules/build_electricity.smk:input_conventional
  - change: greenfield seeding at all substations / custom reactors
    anchor: scripts/build_powerplants.py::add_everywhere_powerplants / ::add_custom_powerplants
      (rule build_powerplants)
    provenance: scripts/build_powerplants.py:add_everywhere_powerplants; scripts/build_powerplants.py:add_custom_powerplants
  - change: nuclear survival into sector networks
    anchor: scripts/add_electricity.py::SECTOR_CARRIERS (nuclear added to it unless
      foresight is overnight, in main)
    provenance: scripts/add_electricity.py:SECTOR_CARRIERS
  - change: uranium bus, store and fuel generator creation
    anchor: scripts/prepare_sector_network.py::add_carrier_buses (fossils list or
      uranium); spatial.uranium in define_spatial
    provenance: scripts/prepare_sector_network.py:add_carrier_buses; scripts/prepare_sector_network.py:spatial.uranium
  - change: brownfield nuclear Links in myopic/perfect foresight
    anchor: scripts/add_existing_baseyear.py::add_power_capacities_installed_before_baseyear
      (rename_fuel, carrier map nuclear->uranium)
    provenance: scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - change: national nuclear phase-out years from config (perfect foresight only)
    anchor: scripts/prepare_perfect_foresight.py::apply_phase_outs (config existing_capacities.phase_outs)
    provenance: scripts/prepare_perfect_foresight.py:apply_phase_outs; config/config.default.yaml:phase_outs
  - change: country-wise capacity limits
    anchor: scripts/solve_network.py::add_CCL_constraints (solving.constraints.CCL)
    provenance: scripts/solve_network.py:add_CCL_constraints
  - change: nuclear cost row / overwrites
    anchor: scripts/process_cost_data.py::prepare_costs / ::overwrite_costs; data/custom_costs.csv
      (costs.custom_cost_fn)
    provenance: scripts/process_cost_data.py:prepare_costs; config/config.default.yaml:custom_cost_fn
  data_dependencies:
  - input: powerplantmatching database (Fueltype Nuclear)
    required_for: existing fleet and (without everywhere_powerplants) siting of extendable
      candidates
    availability: retrieved by the workflow; archive shipped under data/powerplants/
  - input: data/nuclear_p_max_pu.csv (per-country annual availability factors)
    required_for: default availability derating; countries missing from the CSV keep
      p_max_pu = 1
    availability: exists by default in the repo
  - input: cost rows 'nuclear' and 'uranium' in the processed technology-data costs
      file
    required_for: capital/marginal cost, efficiency, lifetime, fuel price
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: data/unit_commitment.csv (nuclear column)
    required_for: unit commitment attributes when conventional.unit_commitment is
      true
    availability: exists by default in the repo
  - input: data/agg_p_nom_minmax.csv
    required_for: country capacity caps/floors (CCL)
    availability: template exists by default; nuclear rows user-authored
  - input: uranium fuel supply on the EU uranium bus
    required_for: brownfield/greenfield nuclear Links in sector runs
    availability: absent at this ref — add_carrier_buses adds bus + store but no supply
      generator for uranium (code edit needed)
---

## pypsa-eur

### Approach

Existing fleet fully covered. "nuclear" is in electricity.conventional_carriers; plants come from powerplantmatching (rule build_powerplants) and attach_conventional_generators adds them as non-extendable Generators aggregated by (bus, carrier), with efficiency, lifetime, capital and marginal cost from the "nuclear" cost row (fuel price copied from the uranium commodity; e.g. in the 2050 processed costs efficiency 0.326 and fuel 3.41 EUR/MWh_th give a marginal cost near 14 EUR/MWh). A country-specific availability derating is applied by default: conventional.nuclear.p_max_pu points at data/nuclear_p_max_pu.csv (per-country annual factors 2009-2024); attach_conventional_generators maps buses to countries and picks the column matching the first snapshot year, falling back to the last column. Optional per-carrier unit commitment via conventional.unit_commitment (data/unit_commitment.csv nuclear column: ramp limits 0.3, p_min_pu 0.5, min up/down 10 h, start-up cost 250). Sector overnight runs: nuclear is not in SECTOR_CARRIERS, so add_electricity keeps the existing nuclear Generators in sector networks (with implicit unlimited uranium priced into their marginal cost). Myopic / perfect foresight: add_electricity skips nuclear Generators and add_existing_baseyear rebuilds the fleet as "nuclear-<grouping year>" Links drawing from the single "EU uranium" bus (rename_fuel Nuclear -> nuclear, carrier map nuclear -> uranium; existing_capacities.conventional_carriers includes uranium so add_carrier_buses creates the EU uranium bus, Store and a priced uranium supply Generator), retiring by DateOut/lifetime; under perfect foresight compose_network additionally applies the national nuclear phase-out years configured in existing_capacities.phase_outs (default rows DE 2022, BE 2025, ES 2027) via apply_phase_outs in prepare_perfect_foresight.py, which caps lifetimes of both Generators and Links of the listed carriers; for overnight/myopic runs the list is ignored with a warning.

### Mechanism

rule build_powerplants -> resources/<run>/powerplants.csv; rule compose_network calls add_electricity.py:attach_conventional_generators (fleet + any extendable conventional carriers; the conventional_nuclear_p_max_pu input generated from the conventional config block applies the per-country derating); costs from rule process_cost_data. Sector: add_electricity drops SECTOR_CARRIERS (plus nuclear unless overnight); myopic brownfield nuclear enters via add_existing_baseyear.py, called from rule compose_network (add_power_capacities_installed_before_baseyear).

### Not covered

No expansion by default ("nuclear" not in electricity.extendable_carriers.Generator); when added there, candidates appear only at buses already hosting nuclear plants unless electricity.everywhere_powerplants seeds zero-capacity 'Nuclear' plants at all substations. No time-varying outage profiles — the derating is one static factor per country-year. No fuel-cycle detail in the electricity workflow (uranium is just a fuel price on the cost row). sector.conventional_generation has no nuclear entry by default, so there is no greenfield nuclear Link in sector runs. No SMR or fusion technology exists (see the small-modular-reactors and nuclear-fusion carrier cards).
