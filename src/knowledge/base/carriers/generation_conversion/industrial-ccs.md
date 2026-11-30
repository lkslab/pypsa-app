---
id: industrial-ccs
title: Industrial carbon capture (CCS/CCU in industry)
summary: 'Capturing CO2 at industrial sources — calcination/chemical process emissions,
  industrial fuel combustion (gas, biomass) and waste incineration — for geological
  storage or utilisation.

  '
when_to_use:
- industrial CCS / CCU
- carbon capture in industry
- cement carbon capture
- process emissions CC
- capture CO2 from industrial gas or biomass use
- waste-to-energy with capture
- CO2 storage limits for industry
- 'pypsa-eur carriers: process emissions CC, gas for industry CC, solid biomass for
  industry CC, waste CHP CC'
- industrial carbon capture
- CCS for cement / steel / industry
- capture process emissions
- post-combustion capture in industry
- CO2 storage and pipelines for industry
- CCUS
- carbon capture retrofits
- 'known in pypsa-eur as: CC, CCS, CO2 sequestration, co2, co2 stored, co2 sequestered,
  co2 vent, CO2 pipeline, gas for industry CC, gas for industry co2 to atmosphere,
  gas for industry co2 to stored, solid biomass for industry CC, solid biomass for
  industry co2 from atmosphere, solid biomass for industry co2 to stored'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:process emissions CC; scripts/prepare_sector_network.py:gas
      for industry CC; scripts/prepare_sector_network.py:solid biomass for industry
      CC; scripts/prepare_sector_network.py:add_co2_tracking; scripts/solve_network.py:add_co2_sequestration_limit;
      scripts/prepare_sector_network.py:waste CHP CC; scripts/prepare_sector_network.py:steel
      carbon capture retrofit; scripts/prepare_sector_network.py:cement carbon capture
      retrofit
  levers:
  - key: sector.co2_sequestration_potential
    effect: Per-horizon cap (MtCO2/a) on total sequestered CO2 — the binding scarcity
      industrial capture competes under (with BECCS, DAC etc.).
    default: '{2020: 0, 2025: 0, 2030: 40, 2035: 100, 2040: 180, 2045: 250, 2050:
      250}'
    provenance: config/config.default.yaml:co2_sequestration_potential; scripts/solve_network.py:add_co2_sequestration_limit
  - key: sector.co2_sequestration_cost
    effect: Cost per tCO2 of geological sequestration (capital_cost of the co2 sequestered
      store link).
    default: '30'
    provenance: config/config.default.yaml:co2_sequestration_cost; scripts/prepare_sector_network.py:co2_sequestration_cost
  - key: sector.regional_co2_sequestration_potential
    effect: 'enable: true distributes storage potential regionally from the CO2StoP
      dataset (attributes, min/max size, years_of_storage).'
    default: 'enable: true'
    provenance: config/config.default.yaml:regional_co2_sequestration_potential; scripts/prepare_sector_network.py:regional_co2_sequestration_potential
  - key: sector.co2_spatial
    effect: Resolve co2 stored (and process emissions) per node instead of one EU
      bus — required for meaningful capture siting.
    default: 'true'
    provenance: config/config.default.yaml:co2_spatial; scripts/prepare_sector_network.py:co2_spatial
  - key: sector.co2_network
    effect: Enable CO2 pipeline transport between nodes (with co2_network_cost_factor
      scaling).
    default: 'true'
    provenance: config/config.default.yaml:co2_network; scripts/prepare_sector_network.py:add_co2_network
  - key: industry.process_emissions_cc
    effect: true adds the 'process emissions CC' link; false leaves the exogenous
      process emissions to the vent link.
    default: 'true'
    provenance: config/config.default.yaml:process_emissions_cc; scripts/prepare_sector_network.py:process_emissions_cc
  - key: industry.gas_for_industry_cc
    effect: true adds 'gas for industry CC' beside the unabated gas for industry link.
    default: 'true'
    provenance: config/config.default.yaml:gas_for_industry_cc; scripts/prepare_sector_network.py:gas_for_industry_cc
  - key: industry.solid_biomass_for_industry_cc
    effect: true adds 'solid biomass for industry CC' (industrial BECCS) beside the
      unabated biomass for industry link.
    default: 'true'
    provenance: config/config.default.yaml:solid_biomass_for_industry_cc; scripts/prepare_sector_network.py:solid_biomass_for_industry_cc
  - key: sector.endogenous_sectors
    effect: Listing steel or cement puts their route CO2 on per-node emission buses
      with a vent link and, with industry.process_emissions_cc, a capture retrofit
      (steel emission CC, cement emission CC).
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors; scripts/prepare_sector_network.py:add_industry
  - key: industry.waste_to_energy_cc
    effect: Adds the 'waste CHP CC' link burning the waste bus (non-sequestered HVC
      plus municipal solid waste) with capture at sector.cc_fraction.
    default: 'false'
    provenance: config/config.default.yaml:waste_to_energy_cc; scripts/prepare_sector_network.py:waste
      CHP CC
  - key: sector.cc_fraction
    effect: Capture rate applied in the waste CHP CC link (other industry capture
      uses the cost rows' capture_rate).
    default: '0.9'
    provenance: config/config.default.yaml:cc_fraction; scripts/prepare_sector_network.py:cc_fraction
  - key: costs.overwrites
    effect: Override 'cement capture' / 'biomass CHP capture' rows (investment, capture_rate
      is NOT in the overwrite list — needs data/custom_costs.csv).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: industrial capture competing for limited storage
    rung: L0
    note: default — capture links present (the three industry *_cc flags default true),
      sequestration capped per horizon
  - variant: more/less CO2 storage or different storage cost
    rung: L1
    note: sector.co2_sequestration_potential / co2_sequestration_cost
  - variant: waste-to-energy with capture
    rung: L1
    note: 'industry.waste_to_energy_cc: true (industry.waste_to_energy for the unabated
      variant)'
  - variant: no industrial CCS scenario
    rung: L0
    note: 'industry.process_emissions_cc, industry.gas_for_industry_cc and industry.solid_biomass_for_industry_cc
      all false; with the routes switch on, industry.process_emissions_cc: false also
      drops the steel and cement retrofits. Setting co2_sequestration_potential to
      0 instead only blocks STORAGE, capture-for-utilisation remains'
  - variant: different capture cost or capture rate for industry
    rung: L1
    note: costs.overwrites investment on 'cement capture'; capture_rate itself needs
      a data/custom_costs.csv row (L3)
  - variant: capture on the coal/coke steel route (blast furnace CCS)
    rung: L0
    note: 'with steel in sector.endogenous_sectors (see [[steel-routes-endogenous]]):
      ''<node> BOF emission CC'' on the BOF''s CO2. On the exogenous path still L2:
      clone the ''gas for industry CC'' pattern onto the ''coal for industry'' link
      in add_industry (coal CO2 intensity, cement capture costs)'
  - variant: retrofit capture per node for steel and cement
    rung: L0
    note: 'sector.endogenous_sectors: [steel, cement] (method [[industry-routes-endogenous]])
      with industry.process_emissions_cc: steel emission CC and cement emission CC
      retrofit links (capture rate and electricity from the technology-data retrofit
      rows), competing with the vent links'
  - variant: model capture heat/steam demand for process-emission capture
    rung: L2
    note: 'replace the free-waste-heat assumption: add a heat input bus to the ''process
      emissions CC'' link (the ''urban central solid biomass CHP CC'' link in add_biomass
      already deducts capture energy via the ''biomass CHP capture'' cost-row attributes
      — use as template)'
  - variant: per-plant capture retrofits with site data
    rung: L5
    note: industry is nodal aggregate demand (the routes switch's retrofits too, even
      where build_industry_plants knows the sites); plant-level retrofit decisions
      need site-resolved structure that does not exist
  where:
  - change: industry capture links (process emissions, gas, solid biomass)
    anchor: scripts/prepare_sector_network.py::add_industry (CC blocks)
    provenance: scripts/prepare_sector_network.py:add_industry
  - change: steel and cement route capture retrofits
    anchor: scripts/prepare_sector_network.py::add_industry (steel and cement blocks)
    provenance: scripts/prepare_sector_network.py:steel carbon capture retrofit; scripts/prepare_sector_network.py:cement
      carbon capture retrofit
  - change: CO2 storage buses, sequestration stores, regional potentials
    anchor: scripts/prepare_sector_network.py::add_co2_tracking
    provenance: scripts/prepare_sector_network.py:add_co2_tracking
  - change: sequestration cap constraint
    anchor: scripts/solve_network.py::add_co2_sequestration_limit (extra_functionality)
    provenance: scripts/solve_network.py:add_co2_sequestration_limit; scripts/solve_network.py:extra_functionality
  - change: CO2 pipeline network
    anchor: scripts/prepare_sector_network.py::add_co2_network
    provenance: scripts/prepare_sector_network.py:add_co2_network
  data_dependencies:
  - input: cost rows 'cement capture' and 'biomass CHP capture' (capital cost, capture_rate,
      heat-input)
    required_for: all industrial capture links
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: CO2StoP-derived regional sequestration potentials
    required_for: regional_co2_sequestration_potential.enable
    availability: exists by default (data/co2stop, processed in add_co2_tracking inputs)
  - input: process emission columns from the industry demand chain
    required_for: sizing the capturable process-emission load
    availability: must be built (rules build_industry_sector_ratios* -> build_industrial_energy_demand_per_node)
  - input: waste bus (non-sequestered HVC from the naphtha accounting; municipal solid
      waste joins once a waste CHP exists)
    required_for: waste CHP CC
    availability: built only with industry.waste_to_energy, industry.waste_to_energy_cc
      or endogenous cement; msw folds in only with sector.municipal_solid_waste
---

## pypsa-eur

### Approach

Broadly covered and on by default in sector runs. add_industry adds, per CO2 node, each behind its own industry flag (all default true, PyPSA/pypsa-eur#2357): (1) "process emissions CC" (industry.process_emissions_cc) — an extendable Link taking the "process emissions" load (calcination + chemical process CO2 collected from the sector-ratio chain) to "co2 stored", priced from the "cement capture" cost row with its capture_rate, the remainder vented; (2) "gas for industry CC" and (3) "solid biomass for industry CC" — capture variants of the industrial fuel links (cement capture capital cost per tCO2, hardcoded energy penalty efficiency 0.9 with a TODO to make it configurable; the biomass variant makes NEGATIVE emissions via bus2 "co2 atmosphere" at -CO2_intensity*capture_rate; flags industry.gas_for_industry_cc and industry.solid_biomass_for_industry_cc). Waste incineration capture ("waste CHP CC") exists behind industry.waste_to_energy_cc (default false). With steel or cement in sector.endogenous_sectors (empty by default; see steel-routes-endogenous, cement-routes-endogenous) the steel and cement blocks of add_industry add per-node capture retrofits on the route CO2 when industry.process_emissions_cc is on: "<node> BOF emission CC" and "<node> gas DRI emission CC" (carrier steel emission CC, "steel carbon capture retrofit") and "<node> cement CC" (carrier cement emission CC, "cement carbon capture retrofit"), each competing with a vent link. Captured CO2 enters the "co2 stored" buses (co2_spatial true), can move through the CO2 pipeline network (co2_network true), be sequestered ("co2 sequestered" stores, capped per horizon by sector.co2_sequestration_potential — 0 until 2030, 40 Mt in 2030, 250 Mt from 2045 — at sector.co2_sequestration_cost, default 30) or be USED (methanolisation, Fischer-Tropsch draw from co2 stored), so industrial CCU is endogenous.

### Mechanism

rule compose_network: add_co2_tracking builds "co2 stored" / "co2 sequestered" buses and stores (regional potentials from CO2StoP via sector.regional_co2_sequestration_potential); add_industry adds the industry capture links; solve_network::add_co2_sequestration_limit enforces the per-horizon cap as an extra_functionality constraint.

### Not covered

On the default exogenous path no capture on industrial coal/coke: the "coal for industry" link (integrated steelworks' coke and coal) vents all CO2 with no CC variant; blast-furnace CCS takes the routes switch (BOF emission CC). No capture on the naphtha/oil feedstock chain (only the downstream "HVC to air" / waste CHP routes on the waste bus). Capture heat/steam demand is not modelled for process emissions ("assume enough local waste heat for CC"). Capture is node-level: the exogenous links share one "cement capture" cost row (process emissions, gas and biomass industry capture alike) and the route retrofits use the steel and cement retrofit rows — no per-plant retrofit, no capture-rate config key (comes from the cost rows / sector.cc_fraction only for waste CHP CC).
