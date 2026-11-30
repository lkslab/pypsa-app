---
id: biomass-bioenergy
title: Biomass / bioenergy (umbrella)
summary: 'Solid biomass and other biogenic energy resources — the regional resource
  potential, its sustainable/unsustainable split, transport between regions, and the
  map of conversion routes (CHP, boilers, industry, fuels) that consume it.

  '
when_to_use:
- add biomass / bioenergy
- solid biomass potential for my region
- wood or agricultural residues as fuel
- energy crops (Miscanthus, willow, poplar)
- limit or expand how much biomass the model can use
- biomass transport between regions
- sustainable vs unsustainable biomass
- biomass imports from outside Europe
- existing wood-fired power plants
- ENSPRESO biomass scenarios
- biomass boilers for building heat
- 'pypsa-eur carrier names: solid biomass, unsustainable solid biomass, unsustainable
  bioliquids, solid biomass transport, solid biomass import, biomass boiler, urban
  central solid biomass CHP, solid biomass for industry'
- add biomass power plants
- model bioenergy
- solid biomass potential for my country
- wood / agricultural residues as fuel
- biomass CHP / district heating from biomass
- burn crop waste for electricity
- existing bagasse / wood-fired plants
- 'known in pypsa-eur as: biomass, solid biomass, solid biomass import, solid biomass
  transport, unsustainable solid biomass, solid biomass to hydrogen, biomass boiler,
  residential rural biomass boiler, residential urban decentral biomass boiler, services
  rural biomass boiler, services urban decentral biomass boiler'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: 'scripts/build_biomass_potentials.py:enspreso_biomass_potentials;
      scripts/build_biomass_potentials.py:add_unsustainable_potentials; scripts/prepare_sector_network.py:add_biomass;
      scripts/prepare_sector_network.py:biomass limit; scripts/add_electricity.py:SECTOR_CARRIERS;
      scripts/build_powerplants.py:"Biogas": "Bioenergy"; scripts/add_existing_baseyear.py:"Bioenergy":
      "urban central solid biomass CHP"; scripts/prepare_sector_network.py:cement
      heat biomass; scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS'
  levers:
  - key: sector.biomass
    effect: 'Master switch for the whole sector biomass chain (add_biomass and the
      biomass-to-methanol calls are gated on it). NOTE: false + sector.industry true
      raises a ValueError in add_industry.'
    default: 'true'
    provenance: config/config.default.yaml:biomass; scripts/prepare_sector_network.py:Industry
      demand includes solid biomass
  - key: biomass.scenario
    effect: 'ENSPRESO scenario for all potentials: ENS_Low / ENS_Med / ENS_High —
      the one-key handle on how much biomass Europe has.'
    default: ENS_Med
    provenance: config/config.default.yaml:biomass.scenario; scripts/build_biomass_potentials.py:enspreso_biomass_potentials
  - key: biomass.year
    effect: ENSPRESO potential year used in overnight runs (myopic/perfect use the
      planning horizon instead, interpolating between the decades 2010-2050).
    default: '2030'
    provenance: config/config.default.yaml:biomass; scripts/build_biomass_potentials.py:AVAILABLE_BIOMASS_YEARS
  - key: biomass.classes
    effect: Maps the 17 ENSPRESO commodities onto 'solid biomass', 'not included',
      'biogas', 'municipal solid waste' — moving e.g. 'Miscanthus, switchgrass, RCG'
      or 'FuelwoodRW' from 'not included' into 'solid biomass' mobilises energy crops
      / roundwood at the generic solid biomass price.
    default: 'solid biomass: [Agricultural waste, Fuelwood residues, Secondary Forestry
      residues - woodchips, Sawdust, Residues from landscape care]; not included:
      energy crops + roundwood; biogas: [Manure solid, liquid; Sludge]; municipal
      solid waste: [Municipal waste]'
    provenance: config/config.default.yaml:classes; scripts/build_biomass_potentials.py:grouper
  - key: biomass.share_unsustainable_use_retained
    effect: Per-horizon-year fraction of today's Eurostat-derived unsustainable solid
      biomass / biogas / bioliquids kept in the system; whatever is retained is FORCED
      to be consumed (operational_limit '==').
    default: '{2020: 1, 2025: 1, 2030: 0.66, 2035: 0.33, 2040: 0, 2045: 0, 2050: 0}'
    provenance: config/config.default.yaml:share_unsustainable_use_retained; scripts/build_biomass_potentials.py:_calc_unsustainable_potential
  - key: biomass.share_sustainable_potential_available
    effect: Per-horizon-year phase-in of the ENSPRESO sustainable potentials (0 in
      2020/2025 — early horizons run on unsustainable biomass only).
    default: '{2020: 0, 2025: 0, 2030: 0.33, 2035: 0.66, 2040: 1, 2045: 1, 2050: 1}'
    provenance: config/config.default.yaml:share_sustainable_potential_available;
      scripts/build_biomass_potentials.py:add_unsustainable_potentials
  - key: sector.biomass_spatial
    effect: true resolves solid biomass (and the unsustainable carriers; MSW now follows
      sector.waste_spatial on the waste bus) per node with the faux-transport generators
      + 'biomass limit' GlobalConstraint; false pools everything on single EU buses.
    default: 'true'
    provenance: config/config.default.yaml:biomass_spatial; scripts/prepare_sector_network.py:define_spatial
  - key: sector.biomass_transport
    effect: true replaces the faux-transport representation with explicit capacity-limited
      'solid biomass transport' Links along the network topology at per-country EUR/MWh/km
      costs (implies spatial resolution).
    default: 'false'
    provenance: config/config.default.yaml:biomass_transport; scripts/prepare_sector_network.py:solid
      biomass transport
  - key: sector.solid_biomass_import
    effect: 'enable: true adds an ''EU solid biomass import'' Store (max_amount TWh
      at price EUR/MWh) feeding every solid biomass node with an upstream_emissions_factor
      share of the biomass CO2 intensity booked to the atmosphere.'
    default: '{enable: false, price: 54, max_amount: 1390, upstream_emissions_factor:
      0.1}'
    provenance: config/config.default.yaml:solid_biomass_import; scripts/prepare_sector_network.py:solid
      biomass import
  - key: sector.biomass_boiler
    effect: true (default) adds extendable decentral biomass boilers on the residential/services
      rural and urban-decentral heat systems, with a pelletizing marginal cost.
    default: 'true'
    provenance: config/config.default.yaml:biomass_boiler; scripts/prepare_sector_network.py:biomass
      boiler
  - key: sector.biomass_to_liquid
    effect: Solid biomass -> oil Fischer-Tropsch route (BtL cost row); electrobiofuels
      (BtL + H2, default true) and biosng / bioH2 / e_biosng / methanol.e_biomethanol
      (default false) sit beside it — details in the hydrogen-fuels family carrier
      cards.
    default: 'true'
    provenance: config/config.default.yaml:biomass_to_liquid; scripts/prepare_sector_network.py:biomass
      to liquid
  - key: electricity.conventional_carriers
    effect: '''biomass'' in this list attaches the existing bioenergy fleet as dispatchable
      Generators in the electricity-only workflow (not extendable by default; add
      ''biomass'' to electricity.extendable_carriers.Generator for expansion at existing
      sites).'
    default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
  boundary:
  - variant: run with the default spatial biomass resource and all conversion routes
    rung: L0
    note: default — sector.biomass, biomass_spatial, biomass_boiler, chp, biomass_to_liquid,
      electrobiofuels, methanol.biomass_to_methanol, biogas_upgrading all on, the
      BtX waste heat to district heating at 0.25; the hydrogen-boosted and biogas
      methanol routes are one config-only method away ([[biogenic-carbon-routes]])
  - variant: more/less biomass Europe-wide
    rung: L0
    note: 'biomass.scenario: ENS_High / ENS_Low (and biomass.year); this rebuilds
      the potentials CSV per region — no scalar override exists'
  - variant: mobilise energy crops or roundwood as fuel
    rung: L1
    note: move the commodities from 'not included' into 'solid biomass' in biomass.classes
      — they then carry the generic 'solid biomass' fuel price
  - variant: explicit inter-regional biomass transport
    rung: L0
    note: 'sector.biomass_transport: true (default is the faux-transport generators
      with a 200 km average-distance surcharge)'
  - variant: single EU biomass pool (no spatial resolution)
    rung: L1
    note: 'sector.biomass_spatial: false with biomass_transport false — everything
      lands on ''EU solid biomass'', and the BtX links on that bus lose their district-heating
      waste heat (no node to attach it to)'
  - variant: keep unsustainable biomass longer / phase it out faster
    rung: L1
    note: edit the biomass.share_unsustainable_use_retained and share_sustainable_potential_available
      year dicts; note retained unsustainable amounts are forced consumption, not
      an option
  - variant: import biomass from outside Europe
    rung: L1
    note: 'sector.solid_biomass_import.enable: true, tune price / max_amount / upstream_emissions_factor'
  - variant: run without biomass
    rung: L1
    note: 'sector.biomass: false — but requires sector.industry: false too (add_industry
      raises ValueError otherwise); also remove ''solid biomass'' from sector.chp.fuel'
  - variant: extendable biomass power in the electricity-only workflow
    rung: L1
    note: 'add ''biomass'' to electricity.extendable_carriers.Generator (candidates
      only at buses with existing Bioenergy plants; electricity.everywhere_powerplants:
      [''Bioenergy''] for greenfield)'
  - variant: power-only biomass plant in sector networks
    rung: L2
    note: no such link and no config path (add_generation's vars(spatial)[carrier]
      lookup cannot resolve 'solid biomass') — add a solid biomass -> AC Link in add_biomass,
      e.g. cloning the urban central solid biomass CHP block without the heat bus
  - variant: feedstock-resolved biomass carriers with own prices (e.g. separate energy-crop
      supply)
    rung: L2
    note: a new class in biomass.classes flows into the potentials CSV automatically,
      but add_biomass reads only the hard-coded columns — add a parallel bus/generator
      block for the new column (plus a cost row for its fuel price, L3)
  - variant: own potentials dataset replacing ENSPRESO
    rung: L3
    note: supply per-region MWh/a values in the biomass_potentials CSV schema (columns
      solid biomass / biogas / municipal solid waste / unsustainable ...) or rewire
      the build_biomass_potentials inputs; the ENSPRESO xlsx path comes from rule
      retrieve_enspreso_biomass
  - variant: country-specific biomass transport costs
    rung: L3
    note: edit data/biomass_transport_costs_supplychain1.csv / _supplychain2.csv consumed
      by rule build_biomass_transport_costs
  - variant: energy-crop land-use competition / cultivation decisions
    rung: L5
    note: nothing exists — potentials are exogenous per region; endogenous land allocation
      needs new components and constraints
  where:
  - change: potential scenario/year, class mapping, unsustainable split
    anchor: scripts/build_biomass_potentials.py (rule build_biomass_potentials; functions
      enspreso_biomass_potentials, add_unsustainable_potentials; grouper from biomass.classes)
    provenance: scripts/build_biomass_potentials.py:add_unsustainable_potentials;
      rules/build_sector.smk:build_biomass_potentials
  - change: biomass supply buses/generators, transport, boilers, CHP, BtX links
    anchor: scripts/prepare_sector_network.py::add_biomass (called from rule compose_network,
      gated by sector.biomass)
    provenance: scripts/prepare_sector_network.py:add_biomass
  - change: 'nodal vs EU-pooled namespaces for biomass/biogas (MSW: spatial.waste,
      sector.waste_spatial)'
    anchor: scripts/prepare_sector_network.py::define_spatial (sector.biomass_spatial
      / biomass_transport / gas_network)
    provenance: scripts/prepare_sector_network.py:define_spatial
  - change: per-country transport cost derivation
    anchor: rule build_biomass_transport_costs (scripts/build_biomass_transport_costs.py,
      inputs data/biomass_transport_costs_supplychain{1,2}.csv)
    provenance: rules/build_sector.smk:build_biomass_transport_costs
  - change: existing bioenergy fleet in the electricity workflow
    anchor: scripts/build_powerplants.py (fueltype fold to Bioenergy) + scripts/add_electricity.py::attach_conventional_generators
    provenance: 'scripts/build_powerplants.py:"Biogas": "Bioenergy"; scripts/add_electricity.py:attach_conventional_generators'
  - change: brownfield biomass CHP and vintaged biomass boilers in myopic runs
    anchor: scripts/add_existing_baseyear.py::add_power_capacities_installed_before_baseyear
      (Bioenergy mapping) and the existing-heating biomass boiler block
    provenance: scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear;
      scripts/add_existing_baseyear.py:biomass boiler
  data_dependencies:
  - input: JRC ENSPRESO_BIOMASS.xlsx (NUTS2 potentials, sheets Glossary + 'ENER -
      NUTS2 BioCom E')
    required_for: all sustainable potentials
    availability: retrieved by the workflow (rule retrieve_enspreso_biomass); Europe/NUTS-2013
      only
  - input: Eurostat energy balances (resources eurostat_energy_balances.csv, nrg_bal
      PPRD rows)
    required_for: the unsustainable solid biomass / biogas / bioliquids columns
    availability: must be built (built by the workflow from retrieved Eurostat data)
  - input: data/biomass_transport_costs_supplychain1.csv + _supplychain2.csv
    required_for: biomass_transport / biomass_spatial cost terms
    availability: exists by default in the repo
  - input: cost rows 'solid biomass', 'fuelwood', 'biodiesel crops', 'biomass boiler',
      'BtL', 'electrobiofuels', 'BioSNG', 'biomass-to-methanol' (incl. efficiency-heat),
      'solid biomass to hydrogen', 'central solid biomass CHP', and for the boosted
      routes the synthesis rows 'Fischer-Tropsch', 'methanolisation', 'methanation'
    required_for: fuel prices and conversion economics
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: NUTS2 shapes (2013), NUTS3 population, Swiss cantons/population
    required_for: regionalising and population-disaggregating potentials
    availability: retrieved by the workflow (rule build_biomass_potentials inputs)
  - input: powerplantmatching database (Bioenergy / Solid Biomass / Biogas fueltypes)
    required_for: existing biomass fleet (electricity workflow) and brownfield CHP
      (myopic)
    availability: retrieved by the workflow; good European coverage
---

## pypsa-eur

### Approach

Sector runs carry a fully spatial, data-driven biomass resource. rule build_biomass_potentials loads the JRC ENSPRESO NUTS2 biomass potentials (scenario biomass.scenario, default ENS_Med; year biomass.year=2030 in overnight runs, else the planning horizon with linear interpolation between the available decades 2010-2050), disaggregates NUTS0-only commodities to NUTS2 by population, area-overlays NUTS2 onto the clustered regions (convert_nuts2_to_regions), and groups the 17 ENSPRESO commodities into carriers via the biomass.classes mapping: "solid biomass" = agricultural waste + forestry residues + sawdust + landscape-care residues; energy crops and roundwood are "not included"; manure and sludge form "biogas"; "Municipal waste" forms "municipal solid waste". add_unsustainable_potentials then adds per-region "unsustainable" solid biomass / biogas / bioliquids columns from Eurostat primary-production balances, scaled by the biomass.share_unsustainable_use_retained ramp (1 today -> 0 by 2040) while sustainable potentials phase in via share_sustainable_potential_available (0 -> 1 by 2040). prepare_sector_network's add_biomass turns this into per-node "solid biomass" buses + Generators (e_sum_max = potential, fuel price from the "solid biomass" cost row; nodal because sector.biomass_spatial defaults true). Default transport representation (biomass_transport false + biomass_spatial true): faux "transported" generators at each node priced with per-country transport cost x 200 km average distance, capped Europe-wide by a "biomass limit" GlobalConstraint; setting sector.biomass_transport true instead builds explicit "solid biomass transport" Links along the network topology. Unsustainable solid biomass (priced with the "fuelwood" row) is FORCED into the system — an "==" operational_limit GlobalConstraint (or e_sum_min = e_sum_max on the generators) makes the model consume exactly the retained amount; unsustainable bioliquids likewise and are converted 1:1 into the oil buses with a negative atmospheric CO2 term so later combustion nets to zero. Overseas imports exist behind sector.solid_biomass_import (default false: 54 EUR/MWh, 1390 TWh cap, 10% upstream emissions). Consumers wired by default: solid biomass for industry (add_industry), urban central solid biomass CHP + CC (see combined-heat-and-power carrier card), decentral biomass boilers on the four rural/urban-decentral heat systems (sector.biomass_boiler), biomass-to-liquid and electrobiofuels (default on), biomass-to- methanol (default on), BioSNG, solid biomass to hydrogen and the hydrogen-boosted e-biomethanol and e-bioSNG (default off) — the BtX routes belong to the hydrogen-fuels family of carrier cards ([[advanced-biofuels]], [[biomass-to-methanol]]); with sector.heating their waste heat (use_biofuel_waste_heat, use_biosng_waste_heat, use_biomethanol_waste_heat, 0.25 each, fork commit f2bd0ecb) feeds district heating at the biomass node, so a BtX plant also earns a heat revenue where the node has district heating; biogas upgrading has its own carrier card (biogas-anaerobic-digestion); municipal solid waste has its own chain (waste-to-energy carrier card: the potential joins the waste bus only with industry.waste_to_energy or industry.waste_to_energy_cc, both default false). With 'cement' in sector.endogenous_sectors (default []) the endogenous cement kiln is a further solid biomass consumer, "<node> cement heat biomass" drawing from the solid biomass buses under the biomass limit. Electricity-only workflow: the existing bioenergy fleet enters as "biomass" conventional Generators ("Solid Biomass" and "Biogas" powerplantmatching fueltypes are folded into "Bioenergy", then carrier "biomass"); in myopic sector runs the same fleet re-enters as brownfield "urban central solid biomass CHP" Links via add_existing_baseyear, and existing decentral biomass boilers are vintaged in from the existing-heating data.

### Mechanism

rule build_biomass_potentials (scripts/build_biomass_potentials.py: enspreso_biomass_potentials -> disaggregate_nuts0 -> convert_nuts2_to_regions -> classes groupby -> add_unsustainable_potentials) writes biomass_potentials_{horizon}.csv in MWh/a; rule build_biomass_transport_costs derives per-country EUR/MWh/km from two JRC supply-chain CSVs; rule compose_network (prepare_sector_network.py) calls add_biomass (gated by sector.biomass) which reads both and creates buses, generators, transport, CHP/boiler/BtX links; define_spatial decides nodal vs EU-pooled namespaces from sector.biomass_spatial / biomass_transport (and gas_network for biogas). Electricity workflow: rule build_powerplants + add_electricity's attach_conventional_generators ("biomass" in electricity.conventional_carriers). Sector runs skip those generators in add_electricity (biomass is in SECTOR_CARRIERS).

### Not covered

No power-only (condensing) biomass electricity plant exists in sector networks — solid biomass reaches electricity only through CHP or upstream fuel conversions, and sector.conventional_generation cannot be pointed at solid biomass because add_generation resolves the fuel via vars(spatial)[carrier], which has no "solid biomass" attribute. One fuel price covers all sustainable solid biomass classes (the "solid biomass" cost row) — no feedstock-resolved cost-supply curves; a class added to biomass.classes produces a new column in the potentials CSV but add_biomass only reads the four hard-coded column names, and ENSPRESO commodities left out of the mapping are silently dropped by the groupby. Turning sector.biomass off while sector.industry is on raises a ValueError ("Industry demand includes solid biomass"). ENSPRESO covers the NUTS 2013 space; AL/BA/RS/ME/XK are patched in by hand-coded population numbers and there is no path to non-European potentials other than the generic import store. No energy-crop cultivation or land-use competition modelling. Biomass transport links have a fixed arbitrary 5e4 MW capacity and cost but no capacity expansion or distance-dependent losses. TRAP — the "biomass limit" constant is the sum of the SELECTED countries' potentials, while the "solid biomass for industry" load is the selection's own exogenous industrial biomass use (JRC-IDEES through the sector ratios, industrial_energy_demand_<year>.csv), with no other source unless sector.solid_biomass_import.enable is true. A small country with heavy industrial biomass use therefore demands more than it may supply and the run is infeasible by construction, before any CO2 or balancing question — hit 2026-10-09: NL-only 2040 at 10 clusters, 16.0 TWh/a solid biomass for industry against a 3.54 TWh/a limit (ENS_Med sustainable potential, the unsustainable share already 0 in 2040), both scenarios infeasible with hydrogen imports on or off, and the solver's IIS ran until the job's time limit. A Europe-wide run meets the same demand from the pooled continental limit, which is why the default never shows it. The structural way out is sector.industry_heat.enable (method industry-heat-endogenous): the endogenised sectors' heat leaves the flat biomass load and becomes band demand that biomass, gas, electricity and hydrogen compete for under the limit — for NL 2040 the exogenous 16.0 TWh/a solid biomass for industry falls to 0.04 TWh/a (the non-endogenised rest) and 42 TWh/a of band heat appears (21.3 / 5.5 / 15.5 TWh/a in 100-200 / 200-500 / 500+ °C), so the limit binds the biomass boilers instead of breaking the run. The second way out is the routes switch, sector.endogenous_sectors: [steel, cement] (method industry-routes-endogenous): build_industrial_energy_demand_per_node zeroes the ENDOGENOUS_SUBSECTORS (Integrated steelworks, DRI + Electric arc, Cement), so their biomass leaves the flat load and the kiln's biomass competes under the limit with gas and waste — partial on its own (for NL 2040 the exogenous block loses 0.35 TWh/a of biomass against a 12.5 TWh/a gap), and on top of industry_heat it shrinks the remaining flat load further. Before a one- country sector study compare the solid biomass column sum of resources/<run>/biomass_potentials_<year>.csv with the solid biomass column of industrial_energy_demand_<year>.csv, and pair the selection with sector.solid_biomass_import.enable: true (54 EUR/MWh, 1390 TWh cap, 10% upstream emissions) or with industry fuel-switching assumptions that cut the biomass demand, and say which.
