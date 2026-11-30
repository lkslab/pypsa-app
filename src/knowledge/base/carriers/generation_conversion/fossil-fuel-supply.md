---
id: fossil-fuel-supply
title: Fossil fuel supply (gas, oil, coal, lignite commodities)
summary: 'Where fossil fuels come from in the model — fuel buses, extraction/import
  supply, storage, refining, prices, and the switch that removes fossil fuels altogether.

  '
when_to_use:
- fossil fuel supply
- gas supply / gas imports / LNG
- oil supply and refining
- coal supply
- fuel prices
- remove fossil fuels / 100% renewable run
- finite fossil reserves
- gas storage
- fuel commodity buses
- 'pypsa-eur carrier names: gas, oil, oil primary, oil refining, coal, lignite'
- where does gas come from in the model
- natural gas supply / gas imports / LNG
- domestic gas or oil production
- fuel imports / fuel import price
- oil price assumption / gas price assumption / coal price
- fossil fuel reserves
- refinery / oil refining / oil products (naphtha, kerosene, diesel)
- gas pipeline network for methane
- coal supply for power plants and industry
- limit or phase out fossil fuel extraction
- 'known in pypsa-eur as: gas, fossil gas, natural gas, methane, oil primary, oil
  refining, imported oil'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_carrier_buses; scripts/prepare_sector_network.py:add_h2_gas_infrastructure;
      scripts/prepare_sector_network.py:define_spatial; scripts/build_gas_input_locations.py:build_gas_input_locations;
      scripts/add_electricity.py:attach_conventional_generators
  levers:
  - key: sector.fossil_fuels
    effect: false removes the fossil supply Generators for coal/gas/oil/lignite from
      add_carrier_buses — the defossilisation switch.
    default: 'true'
    provenance: config/config.default.yaml:fossil_fuels; scripts/prepare_sector_network.py:add_carrier_buses
  - key: sector.gas_network
    effect: true resolves the gas commodity per node with real entry-point-limited
      supply; false collapses gas to one EU bus with an unlimited extendable supply
      generator.
    default: 'true'
    provenance: config/config.default.yaml:gas_network; scripts/prepare_sector_network.py:define_spatial
  - key: industry.oil_refining_emissions
    effect: tCO2/MWh of refining process emissions; > 0 inserts the 'oil primary'
      bus and 'oil refining' link upstream of the oil bus.
    default: '0.013'
    provenance: config/config.default.yaml:oil_refining_emissions; scripts/prepare_sector_network.py:add_carrier_buses
  - key: sector.regional_oil_demand
    effect: true regionalises oil demand carriers (naphtha, kerosene, shipping oil,
      land transport oil...) while supply stays at the EU oil bus.
    default: 'true'
    provenance: config/config.default.yaml:regional_oil_demand; scripts/prepare_sector_network.py:define_spatial
  - key: sector.regional_coal_demand
    effect: true regionalises 'coal for industry' demand; coal supply stays at the
      EU coal bus.
    default: 'false'
    provenance: config/config.default.yaml:regional_coal_demand; scripts/prepare_sector_network.py:define_spatial
  - key: conventional.dynamic_fuel_price
    effect: 'Electricity workflow: monthly World Bank fuel price series replaces static
      costs-row prices in conventional plant marginal costs.'
    default: 'false'
    provenance: config/config.default.yaml:dynamic_fuel_price; scripts/add_electricity.py:attach_conventional_generators
  - key: conventional.fuel_price_rolling_window
    effect: Months of rolling-mean smoothing applied to the monthly fuel price series.
    default: '6'
    provenance: config/config.default.yaml:fuel_price_rolling_window; rules/build_electricity.smk:build_fossil_fuel_prices
  - key: costs.overwrites
    effect: 'Static fuel price overrides per carrier ({fuel: {gas: ..., coal: ...}})
      in prepare_costs; preferred route is a data/custom_costs.csv row (costs.custom_cost_fn).'
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  - key: sector.biogas_upgrading
    effect: true lets upgraded biogas feed the same gas buses ('biogas to gas') —
      the renewable competitor to fossil gas supply.
    default: 'true'
    provenance: config/config.default.yaml:biogas_upgrading; scripts/prepare_sector_network.py:biogas
      to gas
  - key: sector.methanation
    effect: true adds Sabatier links producing synthetic methane into the gas buses
      from H2 + captured CO2.
    default: 'true'
    provenance: config/config.default.yaml:methanation; scripts/prepare_sector_network.py:Sabatier
  - key: co2_budget
    effect: The per-horizon CO2 cap is the de-facto fossil fuel budget — all fossil
      combustion lands on the co2 atmosphere balance constrained by apply_co2_budget_constraints
      -> add_co2limit in compose_network.
    default: 0.72 (2020) ... 0.0 (2050) relative to 1990
    provenance: config/config.default.yaml:co2_budget; scripts/prepare_network.py:apply_co2_budget_constraints
  boundary:
  - variant: default fossil supply (entry-limited gas, unlimited EU oil/coal)
    rung: L0
    note: sector.fossil_fuels true, sector.gas_network true
  - variant: no fossil fuel supply (forced synfuel/biogas system)
    rung: L0
    note: 'sector.fossil_fuels: false — buses and stores remain, supply generators
      are not built'
  - variant: change fossil fuel prices
    rung: L1
    note: 'costs.overwrites {fuel: {...}} (config) or data/custom_costs.csv (L3);
      electricity workflow can instead use conventional.dynamic_fuel_price for historical
      monthly prices'
  - variant: copperplate gas (ignore gas infrastructure)
    rung: L0
    note: 'sector.gas_network: false — one EU gas bus, unlimited extendable supply'
  - variant: cap total fossil gas offtake (volume, not CO2)
    rung: L2
    note: no key; set e_sum_max on the gas supply generators (they are plain Generators
      after add_h2_gas_infrastructure) or add a GlobalConstraint — in the elec workflow
      electricity.gaslimit_enable does this for gas plants only
  - variant: finite oil/coal reserves
    rung: L2
    note: no fossil_reserves mechanism; set e_initial on the carrier Store and drop
      the supply generator in add_carrier_buses
  - variant: differentiated gas supply prices by route (LNG premium vs pipeline)
    rung: L2
    note: entry capacities are per type in gas_input_nodes (lng/pipeline/production
      columns) but one price is applied; split the generator per type in add_h2_gas_infrastructure
      and price each
  - variant: exclude specific supply origins (e.g. no Russian gas)
    rung: L0
    note: already the default — build_gas_input_locations drops entry points from
      RU and BY; excluding others is an L2 edit of its query
  - variant: new LNG terminal or production site
    rung: L3
    note: edit/extend the Global Energy Monitor workbook input or patch gas_input_locations
      output (rule build_gas_input_locations inputs)
  - variant: regional coal/oil supply with transport
    rung: L5
    note: requires reworking define_spatial namespaces and adding transport topology
      + data — nothing exists
  where:
  - change: fuel buses, stores, fossil supply generators, oil refining chain
    anchor: scripts/prepare_sector_network.py::add_carrier_buses (called from add_generation
      and per-carrier call sites)
    provenance: scripts/prepare_sector_network.py:add_carrier_buses; scripts/prepare_sector_network.py:add_generation
  - change: gas entry-point capacity limits, storage e_nom_min, generator pruning
    anchor: scripts/prepare_sector_network.py::add_h2_gas_infrastructure (gas_network
      block)
    provenance: scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - change: LNG/entry/production/storage locations and capacities
    anchor: scripts/build_gas_input_locations.py::build_gas_input_locations (rule
      build_gas_input_locations; GEM workbook + SciGRID files)
    provenance: scripts/build_gas_input_locations.py:build_gas_input_locations; rules/build_sector.smk:build_gas_input_locations
  - change: spatial resolution of each fuel commodity
    anchor: scripts/prepare_sector_network.py::define_spatial (spatial.gas / spatial.oil
      / spatial.coal / spatial.lignite)
    provenance: scripts/prepare_sector_network.py:define_spatial
  - change: monthly fuel price series
    anchor: rule build_fossil_fuel_prices (scripts/build_monthly_prices.py); consumed
      in attach_conventional_generators
    provenance: rules/build_electricity.smk:build_fossil_fuel_prices; scripts/add_electricity.py:attach_conventional_generators
  - change: static fuel prices and their overrides
    anchor: scripts/process_cost_data.py::prepare_costs / ::overwrite_costs; data/custom_costs.csv
    provenance: scripts/process_cost_data.py:prepare_costs; scripts/process_cost_data.py:overwrite_costs
  data_dependencies:
  - input: Global Energy Monitor Europe Gas Tracker workbook (LNG terminals, gas extraction)
      — data/gem/Europe-Gas-Tracker-2024-05.xlsx
    required_for: gas entry capacities (LNG + production)
    availability: exists by default in the repo/data retrieval
  - input: SciGRID_gas IGGIELGN BorderPoints and Storages geojson
    required_for: pipeline entry points from outside scope; existing gas storage volumes
    availability: retrieved by rule retrieve_gas_infrastructure_data
  - input: cost rows 'gas', 'oil', 'coal', 'lignite' (fuel, CO2 intensity) and 'gas
      storage'
    required_for: fuel prices, emissions, storage costs
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: World Bank commodity price workbook
    required_for: conventional.dynamic_fuel_price
    availability: retrieved by the workflow (rule build_fossil_fuel_prices input)
  - input: biomass potentials (biogas) / CO2 chain
    required_for: the renewable competitors on the gas bus (biogas upgrading, Sabatier)
    availability: exists by default in sector runs
---

## pypsa-eur

### Approach

Sector runs: add_carrier_buses creates, per fossil carrier, buses + extendable cyclic Stores (gas storage priced from the "gas storage" cost row, liquid storage from "General liquid hydrocarbon storage (product)") and — while sector.fossil_fuels is true — an extendable supply Generator priced at the carrier's costs-row fuel price. Spatial resolution differs by fuel (define_spatial): gas is per-node when sector.gas_network is true; oil, coal, lignite are single EU buses ("EU oil", "EU coal", "EU lignite"). Gas supply is then made REAL in add_h2_gas_infrastructure: fossil gas generators are deleted at all nodes that have neither LNG terminal, pipeline entry-point from outside the modelled area, nor production site (data from build_gas_input_locations: Global Energy Monitor gas tracker for LNG and extraction, SciGRID_gas BorderPoints for entry — Russian and Belarusian entries excluded), remaining generators become non-extendable with p_nom equal to the summed real entry capacity, and existing gas storage volumes (SciGRID Storages) set e_nom_min on the gas Stores. Oil can carry refining emissions: with industry.oil_refining_emissions > 0, an "oil primary" bus + "oil refining" link releases process CO2 between crude supply and usable oil. LNG as a ship fuel (an exogenous sector.shipping_lng_share, or the endogenous menu of sector.shipping_endogenous) is drawn from the node's gas bus through an extendable "<node> CH4 liquefaction" link (technology-data electricity input and capital cost) onto a "<node> LNG" bus; there is no LNG import path into it, only the gas bus. Electricity workflow: fuels are implicit — marginal cost = VOM + fuel/efficiency from the costs file, optionally time-varying from World Bank monthly commodity prices (conventional.dynamic_fuel_price, rule build_fossil_fuel_prices, smoothing window conventional.fuel_price_rolling_window).

### Mechanism

rule compose_network (prepare_sector_network.py): add_generation/add_carrier_buses create fuel buses on demand for each mapped conventional technology; add_h2_gas_infrastructure applies the gas entry-point logic using gas_input_nodes_simplified from rule build_gas_input_locations. Renewable alternatives feed the same buses: biogas upgrading ("biogas to gas"), Sabatier methanation into the gas buses, Fischer-Tropsch and biomass-to-liquid into the EU oil bus — so "fossil" share is an outcome, not an input (liquids stay pooled). With sector.methanol.grey_methanol or blue_methanol (fork commit f2bd0ecb, default false) gas is also an offtake into the methanol pool, through extendable grey or blue methanol links at each gas location (see e-methanol). Emissions from burning any of these fuels flow to the "co2 atmosphere" bus and are constrained by apply_co2_budget_constraints -> add_co2limit (co2_budget). Green price-based imports of gas/oil are separate links — see the green-energy-imports carrier card.

### Not covered

No finite reserves: supply generators are energy-unlimited (the pypsa-earth fossil_reserves key has no counterpart here) — a fossil budget must come from the CO2 constraint or a custom e_sum_max. Oil, coal and lignite have NO spatial structure (single EU bus each; only their demand can be regionalised via sector.regional_oil_demand / regional_coal_demand) and no import/extraction geography, terminals or transport costs. Fossil gas has no exogenous price scenarios per supplier route (one costs-row price for all entries; entry CAPACITY is differentiated, price is not). No fuel supply curves / price elasticity. sector.fossil_fuels: false removes the fossil supply generators but keeps the buses and stores — synfuels, biogas and (if enabled) green imports must then cover demand; it does not by itself forbid fossil-fired technologies. TRAP — coal has no synthetic backstop: gas gets Sabatier + biogas upgrading, oil gets Fischer-Tropsch + biomass-to-liquid, but NOTHING in the model produces coal, and the remaining "EU coal Store" is cyclic with e_initial 0, so its net annual supply is exactly zero. Any nonzero "coal for industry" demand (exogenous, from the industry sector-ratios; ~30 TWh/a for DE 2050 out of the box) therefore makes fossil_fuels: false INFEASIBLE by construction — before any renewable-potential or balancing question arises (hit 2026-08-07: DE 2-node no-fossil run, solver infeasible, IIS computation OOM). Pair the switch with industry assumptions that eliminate coal demand (steel to H2-DRI/EAF and the other industry fuel-switching keys) or zero the coal-for-industry load explicitly and say so.
