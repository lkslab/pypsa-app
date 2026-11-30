---
id: gas-power-plants
title: Gas power plants (OCGT / CCGT)
summary: 'Natural-gas-fired power stations — open-cycle (OCGT) peakers and combined-cycle
  (CCGT) plants — as dispatchable thermal generation, with an existing fleet, greenfield
  expansion, and (in sector runs) explicit fuel supply from the gas network.

  '
when_to_use:
- add gas power plants
- gas turbines / gas peakers
- OCGT / CCGT capacity expansion
- model existing gas-fired fleet
- remove gas / gas phase-out
- limit gas generation or gas fuel use
- change gas fuel price or gas plant efficiency
- natural gas in the power mix
- backup generation for renewables
- unit commitment / ramping for gas plants
- gas-to-power in sector-coupled runs
- 'pypsa-eur carrier names: OCGT, CCGT, allam gas, H2 turbine'
- gas-fired power in sector-coupled runs (gas bus, fuel supply)
- 'known in pypsa-eur as: OCGT, OCGT marginal, OCGT-heat, CCGT, CCGT marginal, allam,
  gas-to-power/heat'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:attach_conventional_generators; scripts/process_cost_data.py:prepare_costs;
      scripts/prepare_sector_network.py:add_generation; scripts/build_powerplants.py:replace_natural_gas_technology;
      scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  levers:
  - key: electricity.conventional_carriers
    effect: Include/exclude the existing gas fleet (remove 'OCGT'/'CCGT' to drop existing
      gas plants; without them p_nom of any remaining candidates is 0).
    default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.extendable_carriers.Generator
    effect: Which gas technologies can be expanded — both OCGT and CCGT are extendable
      by default (candidates only at buses with existing plants of the same carrier,
      unless everywhere_powerplants is used).
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
      CCGT]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.everywhere_powerplants
    effect: Fueltypes for which zero-capacity plants are placed at ALL substations
      (add_everywhere_powerplants) — e.g. ['Natural Gas'] gives greenfield OCGT/CCGT
      expansion candidates at every bus.
    default: '[] (empty)'
    provenance: config/config.default.yaml:everywhere_powerplants; scripts/build_powerplants.py:add_everywhere_powerplants
  - key: electricity.powerplants_filter
    effect: Pandas query on the fleet (DateIn/DateOut) — tighten to retire or exclude
      gas units by commissioning/retirement year.
    default: (DateOut > 2025 or DateOut != DateOut) and (DateIn < 2026 or DateIn !=
      DateIn)
    provenance: config/config.default.yaml:powerplants_filter; scripts/build_powerplants.py:add_custom_powerplants
  - key: electricity.custom_powerplants
    effect: Pandas query (or true) to inject user rows from data/custom_powerplants.csv
      — e.g. planned gas plants missing from powerplantmatching.
    default: 'false'
    provenance: config/config.default.yaml:custom_powerplants; scripts/build_powerplants.py:add_custom_powerplants
  - key: conventional.unit_commitment
    effect: true attaches committable attributes (ramp limits, min up/down times,
      start-up cost, p_min_pu) per carrier from data/unit_commitment.csv to OCGT/CCGT
      (and coal/lignite/nuclear); solved as linearized UC.
    default: 'false'
    provenance: config/config.default.yaml:unit_commitment; scripts/add_electricity.py:attach_conventional_generators
  - key: conventional.dynamic_fuel_price
    effect: true replaces the static gas fuel price with a monthly World Bank commodity
      price series (rule build_fossil_fuel_prices), applied to both OCGT and CCGT
      marginal costs.
    default: 'false'
    provenance: config/config.default.yaml:dynamic_fuel_price; scripts/add_electricity.py:attach_conventional_generators
  - key: co2_budget.upper
    effect: Per-horizon CO2 cap (fraction of 1990 emissions while co2_budget.relative
      is true, otherwise tCO2/a) turned into a GlobalConstraint by apply_co2_budget_constraints
      inside compose_network — the main brake on gas dispatch in both the electricity-only
      and the sector workflow; co2_budget.lower can add a floor.
    default: '{2020: 0.72, 2025: 0.648, 2030: 0.45, 2035: 0.25, 2040: 0.1, 2045: 0.05,
      2050: 0.0} with relative: true, emissions_scope: CO2'
    provenance: config/config.default.yaml:co2_budget; scripts/prepare_network.py:apply_co2_budget_constraints;
      scripts/prepare_network.py:add_co2limit
  - key: electricity.gaslimit_enable
    effect: true adds a gas-usage GlobalConstraint of electricity.gaslimit MWh_th/a
      on the OCGT/CCGT/CHP carriers.
    default: 'false (gaslimit: false)'
    provenance: config/config.default.yaml:gaslimit_enable; scripts/prepare_network.py:add_gaslimit
  - key: costs.emission_prices
    effect: 'enable: true adds a static CO2 price (co2, currency/tCO2) to gas marginal
      costs; dynamic: true uses a daily spot CO2 price series instead.'
    default: '{enable: false, co2: 0.0, dynamic: false, rolling_window: 90}'
    provenance: config/config.default.yaml:emission_prices; scripts/prepare_network.py:add_emission_prices
  - key: costs.overwrites
    effect: 'Per-technology overwrites of investment/lifetime/FOM/VOM/efficiency/fuel
      applied in prepare_costs (e.g. {fuel: {gas: 30}, efficiency: {CCGT: 0.58}});
      deprecated in favour of the data/custom_costs.csv file (costs.custom_cost_fn).'
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  - key: sector.conventional_generation
    effect: 'Sector runs: generator->fuel mapping consumed by add_generation; OCGT
      and CCGT Links from the gas bus are added at every node. Removing an entry removes
      that technology from sector networks entirely.'
    default: '{OCGT: gas, CCGT: gas}'
    provenance: config/config.default.yaml:conventional_generation; scripts/prepare_sector_network.py:add_generation
  - key: solving.constraints.CCL
    effect: true activates per-country per-carrier capacity min/max from data/agg_p_nom_minmax.csv
      (solving.agg_p_nom_limits.file) — the hook for national gas build caps/floors.
    default: 'false'
    provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
  boundary:
  - variant: run with existing gas fleet plus OCGT and CCGT expansion
    rung: L0
    note: 'default — OCGT/CCGT in both conventional_carriers and extendable_carriers.Generator
      (note: unlike pypsa-earth, CCGT is extendable by default)'
  - variant: gas phase-out (no existing plants, no expansion)
    rung: L1
    note: remove 'OCGT'/'CCGT' from electricity.conventional_carriers AND extendable_carriers.Generator;
      for sector runs also empty sector.conventional_generation
  - variant: greenfield OCGT/CCGT candidates at every bus (electricity workflow)
    rung: L1
    note: 'electricity.everywhere_powerplants: [''Natural Gas''] places zero-capacity
      plants at all substations (add_everywhere_powerplants); in sector runs this
      is already the default via add_generation'
  - variant: unit commitment (ramping, min up/down, start-up cost)
    rung: L0
    note: 'conventional.unit_commitment: true — carrier-level values from data/unit_commitment.csv,
      linearized UC in the solver; edit that CSV for different values (L3)'
  - variant: monthly-varying gas fuel price
    rung: L0
    note: 'conventional.dynamic_fuel_price: true (rule build_fossil_fuel_prices from
      World Bank data, conventional.fuel_price_rolling_window smoothing)'
  - variant: cap or force gas capacity per country
    rung: L1
    note: 'solving.constraints.CCL: true + author rows for OCGT/CCGT in data/agg_p_nom_minmax.csv'
  - variant: limit total gas-fired fuel use (gas budget)
    rung: L1
    note: 'electricity.gaslimit_enable: true + gaslimit in MWh_th; acts on Generators
      only — in sector runs constrain the gas supply side instead (fossil-fuel-supply
      carrier card)'
  - variant: carbon cap or carbon price on gas dispatch
    rung: L1
    note: 'co2_budget.upper per horizon (relative to 1990 or absolute tCO2/a), or
      costs.emission_prices.enable + co2 (dynamic: true for spot-price series); in
      sector runs the same co2_budget cap acts on the co2 atmosphere accounting'
  - variant: override gas fuel price, efficiency or investment cost
    rung: L1
    note: costs.overwrites (config, deprecated) or a row in data/custom_costs.csv
      (costs.custom_cost_fn) — the gas fuel price propagates to both OCGT and CCGT
      in prepare_costs
  - variant: derate availability / set p_max_pu per carrier or per country
    rung: L1
    note: 'add a block under conventional: (e.g. conventional: {OCGT: {p_max_pu: 0.9}});
      a CSV path gives country-specific values, applied via conventional_params in
      attach_conventional_generators (the nuclear block is the template)'
  - variant: add a planned/missing gas plant
    rung: L3
    note: 'row in data/custom_powerplants.csv + electricity.custom_powerplants: true'
  - variant: gas power drawing from the real gas network with entry-point-limited
      supply (sector run)
    rung: L0
    note: automatic — add_generation puts OCGT/CCGT Links on per-node gas buses; supply/pipelines
      per fossil-fuel-supply and natural-gas-pipelines carrier cards
  - variant: CCGT with carbon capture as a utility power plant
    rung: L2
    note: no gas+CC power link exists; clone the coal_cc block in add_h2_gas_infrastructure
      (gas bus0, capture energetics from the 'biomass CHP capture' row at gas CO2
      intensity) — the Allam cycle (sector.allam_cycle_gas) is the existing near-substitute,
      see its own carrier card
  - variant: retrofit existing gas turbines to hydrogen
    rung: L5
    note: not modelled; 'H2 turbine' (sector.hydrogen_turbine, default true) is an
      independent new-build Link with OCGT costs — coupling it to existing OCGT capacity
      needs a bespoke constraint
  where:
  - change: fleet attachment + extendable candidates + UC attributes + dynamic fuel
      price assignment
    anchor: scripts/add_electricity.py::attach_conventional_generators (called from
      rule compose_network)
    provenance: scripts/add_electricity.py:attach_conventional_generators; rules/compose.smk:compose_network
  - change: powerplantmatching Natural Gas -> OCGT/CCGT relabelling; everywhere/custom
      plants
    anchor: scripts/build_powerplants.py::replace_natural_gas_technology / add_everywhere_powerplants
      / add_custom_powerplants (rule build_powerplants)
    provenance: scripts/build_powerplants.py:replace_natural_gas_technology; scripts/build_powerplants.py:add_everywhere_powerplants
  - change: gas fuel price + CO2 intensity copied onto OCGT/CCGT rows; cost overwrites
    anchor: scripts/process_cost_data.py::prepare_costs and ::overwrite_costs (rule
      process_cost_data)
    provenance: scripts/process_cost_data.py:prepare_costs; scripts/process_cost_data.py:overwrite_costs
  - change: CO2 cap / gas budget / emission price in the electricity workflow
    anchor: scripts/prepare_network.py::apply_co2_budget_constraints -> add_co2limit
      / add_gaslimit / add_emission_prices (run inside compose_network)
    provenance: scripts/prepare_network.py:apply_co2_budget_constraints; scripts/prepare_network.py:add_gaslimit;
      scripts/prepare_network.py:add_co2limit
  - change: sector greenfield OCGT/CCGT Links from gas buses
    anchor: scripts/prepare_sector_network.py::add_generation (consumes sector.conventional_generation)
    provenance: scripts/prepare_sector_network.py:add_generation
  - change: brownfield gas fleet in myopic/perfect foresight
    anchor: scripts/add_existing_baseyear.py::add_power_capacities_installed_before_baseyear
      (called from rule compose_network)
    provenance: scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - change: country-wise capacity limits
    anchor: scripts/solve_network.py::add_CCL_constraints (solving.constraints.CCL)
    provenance: scripts/solve_network.py:add_CCL_constraints
  data_dependencies:
  - input: powerplantmatching database (fueltype Natural Gas, technologies OCGT/CCGT)
    required_for: existing fleet and (without everywhere_powerplants) the siting of
      extendable candidates
    availability: retrieved by the workflow (rule build_powerplants input); good European
      coverage
  - input: cost rows 'OCGT', 'CCGT', 'gas' in the technology-data costs file
    required_for: capital/marginal cost, efficiency, lifetime, fuel price, CO2 intensity
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: data/unit_commitment.csv (columns OCGT, CCGT, coal, lignite, nuclear)
    required_for: unit commitment attributes when conventional.unit_commitment is
      true
    availability: exists by default in the repo
  - input: monthly_fuel_price.csv from World Bank commodity prices
    required_for: conventional.dynamic_fuel_price
    availability: must be built (rule build_fossil_fuel_prices, data retrieved by
      workflow)
  - input: data/custom_powerplants.csv
    required_for: user-added gas plants
    availability: template exists by default; rows user-authored
  - input: per-node gas buses with supply (SciGRID-based gas network)
    required_for: sector-run OCGT/CCGT fuel input
    availability: must be built (rules build_gas_network / build_gas_input_locations
      / cluster_gas_network); exists by default in sector workflow
---

## pypsa-eur

### Approach

Fully covered on both fleet and expansion side. Electricity workflow: "OCGT" and "CCGT" are both in electricity.conventional_carriers AND both in electricity.extendable_carriers.Generator by default, so the existing fleet (from the powerplantmatching database via rule build_powerplants, where fueltype "Natural Gas" rows are re-labelled OCGT/CCGT by replace_natural_gas_technology and carrier_dict in load_and_aggregate_powerplants) is attached as Generators with p_nom_min = p_nom, and the same carriers are simultaneously extendable. rule process_cost_data copies the "gas" cost row's fuel price and CO2 intensity onto the OCGT and CCGT rows (prepare_costs), so marginal cost = VOM + gas fuel / efficiency and CO2 policies bind on gas dispatch. Optional per-carrier unit commitment (ramp limits, min up/down time, start-up cost, p_min_pu from data/unit_commitment.csv) is wired via conventional.unit_commitment, solved as linearized UC (solving.options.linearized_unit_commitment). Optional monthly dynamic fuel prices from World Bank commodity data via conventional.dynamic_fuel_price (rule build_fossil_fuel_prices); in attach_conventional_generators the gas price series is assigned to both OCGT and CCGT. Sector workflow: add_electricity skips the gas generators (OCGT and CCGT are in SECTOR_CARRIERS) and add_generation adds OCGT and CCGT as extendable Links at EVERY node (sector.conventional_generation: {OCGT: gas, CCGT: gas}), drawing from per-node gas buses (sector.gas_network true) with CO2 to "co2 atmosphere" — greenfield siting is unrestricted there. With myopic/perfect foresight, add_existing_baseyear rebuilds the existing OCGT/CCGT fleet as gas->AC Links with build_year and lifetime per grouping year (add_power_capacities_installed_before_baseyear).

### Mechanism

rule build_powerplants -> resources/<run>/powerplants.csv; rule compose_network (scripts/compose_network.py) calls scripts/add_electricity.py whose attach_conventional_generators adds fleet + extendable candidates with costs from rule process_cost_data (scripts/process_cost_data.py::prepare_costs); the same rule then runs scripts/prepare_network.py, which applies add_gaslimit / add_emission_prices from config switches (electricity.gaslimit_enable, costs.emission_prices.enable) and the per-horizon CO2 cap from the top-level co2_budget block (apply_co2_budget_constraints -> add_co2limit). There are no opts wildcards any more; every switch is a config key. Sector: the sector part of compose_network runs prepare_sector_network.py:add_generation (gas Links per node) after add_carrier_buses has created gas buses, supply and stores.

### Not covered

In the electricity workflow, extendable OCGT/CCGT candidates only appear at buses that already host a plant of that carrier in the powerplantmatching data — greenfield siting at all substations needs electricity.everywhere_powerplants (L1, empty by default). No gas power plant with carbon capture exists in either workflow as a plain generator: capture on gas-to-power is only available in sector runs as "urban central gas CHP CC" (see combined-heat-and-power carrier card) or as the Allam cycle ("allam gas", sector.allam_cycle_gas, default false — covered by its own carrier card). No hydrogen retrofitting of existing gas turbines (an independent extendable "H2 turbine" Link using OCGT costs exists in sector runs via sector.hydrogen_turbine, but it is a new asset, not a conversion). Unit commitment attributes apply per carrier Europe-wide from one CSV — no per-plant or per-country UC data. In the electricity-only workflow gas fuel is an unlimited commodity at the costs-row price (no supply, import or storage modelling — sector runs add all of that, see fossil-fuel-supply and natural-gas-pipelines carrier cards). Methanol-fired OCGT ("OCGT methanol", enabled by default via sector.methanol.methanol_to_power.ocgt) is a separate technology, not documented here.
