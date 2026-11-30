---
id: waste-to-energy
title: Waste-to-energy (waste incineration, waste CHP, municipal solid waste)
summary: 'Energy recovery from waste streams — municipal solid waste and non-recycled
  plastics (HVC) — in incineration/CHP plants producing electricity and district heat,
  optionally with carbon capture.

  '
when_to_use:
- waste to energy
- waste incineration
- municipal solid waste / MSW
- burn plastics / HVC waste
- waste CHP
- energy from garbage / refuse
- waste incineration with carbon capture
- existing waste-fired power plants
- 'pypsa-eur carrier names: waste, waste CHP, waste CHP CC, municipal solid waste,
  non-sequestered HVC, HVC to air, waste transport, cement heat waste'
- MSW power / municipal solid waste to electricity
- energy from waste / EfW plant
- waste-to-energy plant
- incinerator with energy recovery
- 'known in pypsa-eur as: municipal solid waste, waste, waste CHP, waste CHP CC'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:waste CHP; scripts/prepare_sector_network.py:add_waste;
      scripts/prepare_sector_network.py:non-sequestered HVC; scripts/prepare_sector_network.py:HVC
      to air; scripts/prepare_sector_network.py:municipal solid waste; scripts/process_cost_data.py:prepare_costs;
      scripts/add_electricity.py:attach_conventional_generators; scripts/add_electricity.py:SECTOR_CARRIERS;
      scripts/build_biomass_potentials.py:enspreso_biomass_potentials
  levers:
  - key: industry.waste_to_energy
    effect: true builds the waste sector (add_waste) and adds extendable 'waste CHP'
      Links burning the waste bus into electricity + district heat at every node.
    default: 'false'
    provenance: config/config.default.yaml:waste_to_energy; scripts/prepare_sector_network.py:waste
      CHP
  - key: industry.waste_to_energy_cc
    effect: true builds the waste sector and adds the 'waste CHP CC' variant (capture
      share sector.cc_fraction of the oil CO2 intensity to co2 stored).
    default: 'false'
    provenance: config/config.default.yaml:waste_to_energy_cc; scripts/prepare_sector_network.py:waste
      CHP CC
  - key: sector.municipal_solid_waste
    effect: true folds the MSW potential into the waste bus as a carbon-neutral, must-use
      fuel. Only used when add_waste runs.
    default: 'false'
    provenance: config/config.default.yaml:municipal_solid_waste; scripts/prepare_sector_network.py:municipal_solid_waste
  - key: sector.waste_spatial
    effect: true resolves the waste bus (and HVC and MSW generators) per node, population-distributed;
      false pools everything on one EU bus.
    default: 'false'
    provenance: config/config.default.yaml:waste_spatial; scripts/prepare_sector_network.py:define_spatial
  - key: sector.biomass_transport
    effect: With sector.waste_spatial, also adds fixed-capacity 'waste transport'
      links along the biomass transport corridors (and the solid biomass transport
      it is named after).
    default: 'false'
    provenance: config/config.default.yaml:biomass_transport; scripts/prepare_sector_network.py:waste
      transport
  - key: electricity.conventional_carriers
    effect: '''waste'' entry attaches the existing waste incineration fleet in electricity-only
      runs; remove it to drop them. Ignored for waste in sector runs.'
    default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: industry.HVC_environment_sequestration_fraction
    effect: Share of plastics waste permanently sequestered (never burnable), scales
      the fuel available to waste CHP down.
    default: '0.0'
    provenance: config/config.default.yaml:HVC_environment_sequestration_fraction;
      scripts/prepare_sector_network.py:plastic_waste_co2_per_naphtha
  - key: sector.cc_fraction
    effect: Capture rate of the waste CHP CC (and SMR CC) links.
    default: '0.9'
    provenance: config/config.default.yaml:cc_fraction; scripts/prepare_sector_network.py:waste
      CHP CC
  - key: sector.HVC_demand_factor
    effect: Scales the HVC (naphtha) demand and with it the non-sequestered HVC energy
      the waste bus must take.
    default: '1.0'
    provenance: config/config.default.yaml:HVC_demand_factor; scripts/prepare_sector_network.py:add_waste
  - key: biomass.classes
    effect: The 'municipal solid waste' class maps ENSPRESO feedstock 'Municipal waste'
      into the MSW potential; edit to re-scope what counts as MSW.
    default: 'municipal solid waste: [Municipal waste]'
    provenance: config/config.default.yaml:biomass.classes; scripts/build_biomass_potentials.py:enspreso_biomass_potentials
  - key: industry.HVC_primary_fraction
    effect: 'Upstream: plastics production route shares (with mechanical/chemical
      recycling fractions) set how much naphtha, and therefore burnable HVC waste,
      exists per horizon.'
    default: ramps 0.88 (2020) to 0.4 (2050)
    provenance: config/config.default.yaml:HVC_primary_fraction; scripts/prepare_sector_network.py:add_industry
  boundary:
  - variant: existing waste incineration plants dispatching in the electricity workflow
    rung: L0
    note: default in electricity-only runs, 'waste' in electricity.conventional_carriers,
      costs synthesised from the waste CHP row
  - variant: burn plastic waste in CHPs (sector run)
    rung: L0
    note: 'industry.waste_to_energy: true; heat side needs district heating nodes'
  - variant: waste CHP with carbon capture
    rung: L1
    note: 'industry.waste_to_energy_cc: true (+ industry.waste_to_energy for the unabated
      variant alongside); capture rate via sector.cc_fraction'
  - variant: municipal solid waste as a fuel
    rung: L0
    note: 'sector.municipal_solid_waste: true together with a waste-to-energy flag:
      the MSW potential joins the waste bus, carbon-neutral, and must be used in full'
  - variant: regional waste and moving it to the CHP sites
    rung: L1
    note: 'sector.waste_spatial: true for nodal waste buses, plus sector.biomass_transport:
      true for transport links; links are fixed at 5e4 MW, not extendable'
  - variant: waste as a cement kiln fuel
    rung: L0
    note: 'sector.endogenous_sectors: [cement] ([[cement-routes-endogenous]]): ''<node>
      cement heat waste'' draws from the waste bus'
  - variant: change MSW potential or scope
    rung: L3
    note: edit biomass.classes 'municipal solid waste' membership (config, L1) only
      re-maps existing ENSPRESO categories; different totals need edited biomass_potentials
      data or another biomass.scenario
  - variant: gate fees (negative waste fuel price)
    rung: L2
    note: the MSW generator marginal_cost is 0 in add_waste; set a negative marginal_cost
      there
  - variant: force or cap waste incineration capacity
    rung: L2
    note: no config key; set p_nom_min/p_nom_max on the waste CHP n.add calls in add_waste;
      the must-use waste must still have an outlet (HVC to air remains the relief
      valve)
  - variant: brownfield waste CHP fleet in sector runs
    rung: L5
    note: no waste mapping in add_existing_baseyear and add_electricity skips the
      elec-workflow waste generators in sector runs (SECTOR_CARRIERS); carrying them
      into sector networks with heat output is bespoke
  - variant: electricity-only waste plant expansion
    rung: L1
    note: add 'waste' to electricity.extendable_carriers.Generator (candidates at
      existing waste plant buses; electricity-only runs, sector runs drop it)
  - variant: landfill gas / RDF export / separate waste heat-only boilers
    rung: L5
    note: no such chains exist anywhere in the workflow
  where:
  - change: waste bus, non-sequestered HVC generator, HVC to air, waste CHP and waste
      CHP CC links, MSW generator and feed link, waste transport
    anchor: scripts/prepare_sector_network.py::add_waste (called with industry.waste_to_energy,
      industry.waste_to_energy_cc or cement in sector.endogenous_sectors)
    provenance: scripts/prepare_sector_network.py:add_waste; scripts/prepare_sector_network.py:HVC
      to air
  - change: the naphtha link's carbon booking with and without the waste sector
    anchor: scripts/prepare_sector_network.py::add_industry (naphtha for industry
      conversion) and ::plastic_waste_co2_per_naphtha
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:plastic_waste_co2_per_naphtha
  - change: MSW potential from ENSPRESO + eurostat renewable municipal waste
    anchor: scripts/build_biomass_potentials.py::enspreso_biomass_potentials (rule
      build_biomass_potentials; biomass.classes config)
    provenance: scripts/build_biomass_potentials.py:enspreso_biomass_potentials; rules/build_sector.smk:build_biomass_potentials
  - change: electricity-workflow waste fleet and its synthesised cost row
    anchor: scripts/add_electricity.py::attach_conventional_generators; scripts/process_cost_data.py::prepare_costs
      (waste = waste CHP row)
    provenance: scripts/add_electricity.py:attach_conventional_generators; scripts/process_cost_data.py:waste
      CHP
  - change: spatial resolution of the waste stream (regional vs EU)
    anchor: scripts/prepare_sector_network.py::define_spatial (spatial.waste, sector.waste_spatial)
    provenance: scripts/prepare_sector_network.py:define_spatial; scripts/prepare_sector_network.py:non-sequestered
      HVC
  data_dependencies:
  - input: cost rows 'waste CHP', 'waste CHP CC' (efficiency, efficiency-heat, VOM)
      and 'biomass CHP capture'
    required_for: waste CHP economics and the CC variant; also the elec-workflow 'waste'
      carrier
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: industrial_energy_demand (naphtha column, process emission from feedstock)
    required_for: sizing the non-sequestered HVC waste stream
    availability: must be built (industry demand chain, default in sector workflow)
  - input: biomass_potentials CSV with 'municipal solid waste' column (ENSPRESO +
      eurostat)
    required_for: MSW potentials
    availability: must be built (rule build_biomass_potentials); exists by default,
      read by add_waste whenever it runs, used only with sector.municipal_solid_waste
  - input: urban central heat buses
    required_for: the heat output of waste CHP
    availability: must be built (heat workflow); waste CHP at non-DH nodes degrades
      to power-only
  - input: powerplantmatching database (fueltype Waste)
    required_for: existing waste fleet in the electricity workflow
    availability: retrieved by the workflow; coverage of small incinerators varies
  - input: co2 stored buses / sequestration chain
    required_for: waste CHP CC
    availability: exists by default in sector runs
---

## pypsa-eur

### Approach

Waste-to-energy is first-class in BOTH workflows. Electricity workflow: "waste" is in electricity.conventional_carriers by default, so existing waste incineration plants from powerplantmatching are attached as conventional Generators; rule process_cost_data synthesises the "waste" cost row by copying the "waste CHP" row and setting its CO2 intensity to the oil value (prepare_costs), so waste dispatch carries costs and emissions. Sector workflow: upstream's waste sector (PyPSA/pypsa-eur#1654), OFF by default. add_waste runs only with industry.waste_to_energy, industry.waste_to_energy_cc or "cement" in sector.endogenous_sectors. It builds a "non-sequestered HVC" bus, one "EU non-sequestered HVC" by default or one per node with sector.waste_spatial, fed by a "non-sequestered HVC" Generator: the share of the naphtha-derived plastics that is neither process-emitted nor sequestered (industry.HVC_environment_sequestration_fraction, scaled by sector.HVC_demand_factor), distributed by population, with e_sum_min = e_sum_max = that energy so it MUST be used within the year, either burnt without energetic use through an extendable "<loc> HVC to air" link (CO2 at the oil intensity) or, with industry.waste_to_energy, in extendable "<node> waste CHP" Links (bus0 = waste bus, bus1 = electricity, bus2 = urban central heat where a district heating bus exists, bus3 = co2 atmosphere; cost row "waste CHP" with efficiency-heat). industry.waste_to_energy_cc adds a "waste CHP CC" variant capturing sector.cc_fraction of the oil CO2 intensity into the co2 stored buses. With sector.municipal_solid_waste (default false) a "municipal solid waste" bus and Generator per waste location (potentials from build_biomass_potentials: ENSPRESO class "Municipal waste" under biomass.classes, plus the eurostat "Renewable municipal waste" unsustainable share; e_sum_min = e_sum_max forcing full use) and a "<loc> municipal solid waste to waste" link feed the waste bus and take the oil CO2 intensity out of the atmosphere, since MSW is counted carbon-neutral. sector.biomass_transport with sector.waste_spatial adds non-extendable "waste transport" links along the biomass transport corridors at the biomass transport costs. When add_waste does not run, the naphtha link releases the non-sequestered HVC carbon directly. With "cement" in sector.endogenous_sectors the cement kiln heat can come from the same bus ("<node> cement heat waste", see [[cement-routes-endogenous]]).

### Mechanism

Electricity: rule build_powerplants + rule compose_network calling add_electricity.py (attach_conventional_generators). Sector: the prepare_sector_network.py part of compose_network. add_industry builds the naphtha link and books the plastic waste carbon on it (plastic_waste_co2_per_naphtha) only when none of the three add_waste triggers is set; add_waste builds the waste bus, the HVC and MSW generators, HVC to air, the waste CHP / CC links and waste transport; define_spatial resolves spatial.waste per node or EU-wide by sector.waste_spatial.

### Not covered

Both waste-to-energy flags default to FALSE, so the default sector run has no waste bus at all: the naphtha link vents the non-sequestered plastic carbon and there is no MSW. The existing waste fleet (electricity workflow "waste" generators) is power-only and is not attached in sector runs ("waste" is in SECTOR_CARRIERS, which add_electricity skips when sector is enabled), so there is no brownfield waste CHP; add_existing_baseyear has no waste mapping. Waste CHP heat only reaches nodes that have an "urban central heat" bus (empty bus2 elsewhere, plants there are effectively electricity-only). With the default EU waste bus every node's waste CHP draws from one pool. No landfill gas, no anaerobic-digestion pathway distinct from biogas, no refuse-derived-fuel export, no gate-fee (negative fuel price) representation: the MSW and HVC generators carry marginal cost 0 in add_waste. The waste CHP has no back-pressure constraint (same dormancy as all CHP, see combined-heat-and-power carrier card).
