---
id: steel-demand
title: Iron & steel industry demand
summary: 'Energy (and, where modelled, material/process-emission) demand of iron and
  steel making — blast-furnace/basic-oxygen (integrated) routes, electric arc furnaces
  (EAF), and direct-reduced-iron (DRI) routes — placed at steel plant locations and
  fed by electricity, coal/coke, gas, hydrogen and heat.

  '
when_to_use:
- add steel demand / steel industry to the model
- green steel, hydrogen DRI, H2 steelmaking
- switch blast furnace to electric arc furnace / scrap recycling share
- primary vs secondary steel production
- steel plant locations / where is steel made
- decarbonise heavy industry - steel
- coking coal / coke demand of industry
- steel production tonnage scenarios
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - 'steel modelled per process with production tonnage as driver: oxygen (BF/BOF)
    steel vs electric (EAF) steel as separate processes'
  - upstream processes coke ovens and sinter plants carried explicitly with own energy
    carriers and emissions
  - technology diffusion of saving options (e.g. scrap preheating, top-gas recovery)
    per process rather than a single interpolation fraction
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://github.com/fraunhofer-isi/forecast-sites
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industrial_production_per_country.py:Integrated steelworks;scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction;scripts/build_industry_sector_ratios.py:def
      iron_and_steel;scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_IS_BF_E;scripts/build_industrial_energy_demand_per_country_today.py:add_coke_ovens;scripts/build_industrial_distribution_key.py:prepare_gem_steel_database;scripts/build_industrial_energy_demand_per_node.py;scripts/prepare_sector_network.py:mwh_coal_per_mwh_coke;scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS;scripts/prepare_sector_network.py:add_industry
  levers:
  - key: industry.St_primary_fraction
    effect: Fraction of steel from primary (ore-based) production per planning horizon;
      remainder becomes secondary EAF (scrap).
    default: '{2020: 0.6, ..., 2050: 0.3}'
    provenance: config/config.default.yaml:St_primary_fraction;scripts/build_industrial_production_per_country_tomorrow.py:st_primary_fraction
  - key: industry.DRI_fraction
    effect: Fraction of the remaining primary steel produced via DRI + EAF instead
      of integrated steelworks, per horizon. Dormant for primary steel once steel
      is in sector.endogenous_sectors (the model picks the route; the split only feeds
      the summed primary load).
    default: '{2020: 0, 2025: 0, 2030: 0.05, ..., 2050: 1}'
    provenance: config/config.default.yaml:DRI_fraction;scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction
  - key: industry.H2_DRI
    effect: Hydrogen demand of the DRI route in MWh_H2/t steel.
    default: '1.7'
    provenance: config/config.default.yaml:H2_DRI;scripts/build_industry_sector_ratios.py:H2_DRI
  - key: industry.elec_DRI
    effect: Extra electricity demand of the DRI shaft in MWh/t steel.
    default: '0.322'
    provenance: config/config.default.yaml:elec_DRI;scripts/build_industry_sector_ratios.py:elec_DRI
  - key: industry.sector_ratios_fraction_future
    effect: Interpolation weight between today's country-specific MWh/t and best-in-class
      future ratios, per horizon.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future;scripts/build_industry_sector_ratios_intermediate.py:fraction_future
  - key: industry.reference_year
    effect: Base year for production tonnage and today's energy intensities.
    default: '2023'
    provenance: config/config.default.yaml:reference_year;scripts/build_industrial_production_per_country.py:reference_year
  - key: sector.endogenous_sectors
    effect: 'List of endogenised subsectors: with steel listed, primary steel (Integrated
      + DRI) becomes a per-node steel load met by BOF / H2-DRI / gas-DRI + EAF links
      the model sizes; with existing_capacities.industry_plants under myopic/perfect
      foresight the existing blast furnaces and gas DRI from build_industry_plants
      enter as dated brownfield links.'
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors;scripts/prepare_sector_network.py:add_industry;scripts/add_existing_baseyear.py:add_existing_industry
  - key: existing_capacities.blast_furnace_announced_retirement
    effect: 'With the routes and existing_capacities.industry_plants on under myopic/perfect:
      true retires each existing blast furnace at its GEM announced retirement year;
      false keeps the 40-year catalogue lifetime.'
    default: 'true'
    provenance: config/config.default.yaml:blast_furnace_announced_retirement;scripts/add_existing_baseyear.py:add_existing_industry
  - key: sector.hbi_relocation
    effect: 'With the routes on: one EU-wide hbi bus instead of one per node, so iron
      can be reduced where hydrogen is cheap and moved free of cost to the EAFs at
      the steel sites.'
    default: 'false'
    provenance: config/config.default.yaml:hbi_relocation;scripts/prepare_sector_network.py:hbi_relocation
  boundary:
  - variant: change primary vs recycled steel share
    rung: L0
    note: industry.St_primary_fraction per-year dict.
  - variant: hydrogen-DRI rollout speed
    rung: L1
    note: reshape the industry.DRI_fraction per-year ramp (exogenous route mode only;
      dormant for primary steel with steel in sector.endogenous_sectors); H2_DRI /
      elec_DRI tune the intensity.
  - variant: faster efficiency progress toward best-in-class intensities
    rung: L0
    note: industry.sector_ratios_fraction_future.
  - variant: scale total steel production volume
    rung: L3
    note: no steel demand factor in config — override resources/industrial_production_per_country.csv
      (or edit build_industrial_production_per_country_tomorrow.py).
  - variant: change per-route energy intensity assumptions beyond H2_DRI/elec_DRI
    rung: L2
    note: iron_and_steel() in build_industry_sector_ratios.py encodes the JRC-sheet
      slicing and electrification assumptions.
  - variant: different steel plant siting (e.g. announced plants only)
    rung: L2
    note: status/retirement filters per process hardcoded in prepare_gem_steel_database
      / build_nodal_distribution_key.
  - variant: endogenous route choice (model optimises BF vs DRI)
    rung: L0
    note: 'with steel in sector.endogenous_sectors (see [[steel-routes-endogenous]]
      and the method [[industry-routes-endogenous]]): add_industry builds BOF, H2
      DRI, gas DRI, DRI and EAF links on a per-node steel bus, at technology-data
      intensities that do not match JRC-IDEES.'
  - variant: existing steel plants sited from the GEM Global Iron and Steel Tracker
      (brownfield blast furnaces and gas DRI, announced retirement)
    rung: L0
    note: 'with steel in sector.endogenous_sectors and existing_capacities.industry_plants:
      true under foresight myopic or perfect: build_industry_plants locates the units,
      add_existing_industry adds them as dated non-extendable links in the first horizon;
      existing_capacities.blast_furnace_announced_retirement sets the retirement.'
  where:
  - change: route split (primary/DRI/EAF fractions)
    anchor: scripts/build_industrial_production_per_country_tomorrow.py
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:fraction_persistent_primary
  - change: per-route MWh/t intensities
    anchor: scripts/build_industry_sector_ratios.py:iron_and_steel
    provenance: scripts/build_industry_sector_ratios.py:def iron_and_steel
  - change: today's energy demand incl. coke ovens
    anchor: scripts/build_industrial_energy_demand_per_country_today.py:add_coke_ovens
    provenance: scripts/build_industrial_energy_demand_per_country_today.py:add_coke_ovens
  - change: GSPT-based nodal keys per steel process
    anchor: rule build_industrial_distribution_key -> prepare_gem_steel_database
    provenance: rules/build_sector.smk:gem_gspt;scripts/build_industrial_distribution_key.py:prepare_gem_steel_database
  - change: network loads (coal for industry, H2 for industry, ...)
    anchor: scripts/prepare_sector_network.py:add_industry
    provenance: scripts/prepare_sector_network.py:def add_industry
  - change: endogenous primary steel routes (steel/hbi/DRI reduction buses, route
      links, vent and capture)
    anchor: scripts/prepare_sector_network.py:add_industry (steel block); existing
      plants in scripts/add_existing_baseyear.py:add_existing_industry
    provenance: scripts/prepare_sector_network.py:add_industry;scripts/add_existing_baseyear.py:add_existing_industry;rules/build_sector.smk:build_industry_plants
  data_dependencies:
  - input: JRC-IDEES-2023 Industry + EnergyBalance workbooks (per country)
    required_for: production tonnage and energy intensities
    availability: must be built (retrieved); EU27 native, non-EU27 scaled from Eurostat
      balances
  - input: GEM Global Steel Plant Tracker xlsx (rules.retrieve_gem_gspt)
    required_for: process-specific nodal distribution keys
    availability: must be built (retrieved); Europe filter applied
  - input: GEM Global Iron and Steel Tracker iron unit data (blast furnaces and direct
      reduction furnaces with capacity, most recent relining and announced retirement)
    required_for: brownfield steel plants under myopic/perfect foresight with the
      routes switch and existing_capacities.industry_plants
    availability: retrieved from the archive only (rule retrieve_gem_gspt, release
      september-2026-v1)
  - input: Eurostat energy balances + coke transformation output
    required_for: non-EU27 scaling and coke-oven energy in integrated route
    availability: must be built (retrieved)
  demand_dimensions:
    driver: kton/a crude steel per route (Integrated / DRI + Electric arc / Electric
      arc) times MWh/t sector ratios
    spatial: GEM GSPT nominal capacities per process (EAF / DRI + EAF / Integrated);
      population fallback where absent
    temporal: annual-constant loads (p_set = annual / nhours)
    scenario: per-planning-horizon dicts (St_primary_fraction, DRI_fraction (exogenous
      route mode), sector_ratios_fraction_future) resolved against the planning_horizons
      list (one compose_network run per horizon)
---

## pypsa-eur

### Approach

Full production-tonnage chain with explicit routes: today's kton/a of "Integrated steelworks" and "Electric arc" per country from JRC-IDEES (Eurostat-scaled for non-EU27), a future route split into Integrated / DRI + Electric arc / Electric arc driven by St_primary_fraction and DRI_fraction per planning horizon, per-route energy intensities (MWh/t) incl. coke, coal, methane, electricity, low-T heat, H2 for DRI and process emissions, sited at GEM GSPT plants with process-specific capacity keys (EAF / DRI + EAF / Integrated).

### Mechanism

build_industrial_production_per_country reads JRC-IDEES sheet ISI physical output rows (Electric arc, Integrated steelworks); build_industrial_production_per_country_tomorrow reallocates total steel with St_primary_fraction and splits primary into DRI via DRI_fraction; build_industry_sector_ratios:iron_and_steel derives best-case MWh/t per route (DRI route = EAF ratios + H2_DRI hydrogen + elec_DRI electricity); build_industry_sector_ratios_intermediate interpolates today's country-specific ratios toward best-case via sector_ratios_fraction_future; build_industrial_energy_demand_per_country_today uses JRC energy-balance sheets FC_IND_IS_BF_E / FC_IND_IS_EA_E and adds 75% of coke-oven consumption (add_coke_ovens, fed at a6c45e5 by the new rule build_transformation_output_coke: transformation output of coke ovens extracted from the Eurostat energy balances); build_industrial_distribution_key:prepare_gem_steel_database builds EAF/DRI+EAF/Integrated keys from GSPT nominal capacities; build_industrial_energy_demand_per_node multiplies nodal tonnage by ratios; prepare_sector_network:add_industry places the loads (coal+coke folded into "coal for industry" with mwh_coal_per_mwh_coke, H2 for industry, gas for industry, industry electricity, low-temperature heat, process emissions).

### Not covered

By default steel routes are exogenous fractions, not an optimisation choice; process heat is part of the fixed per-route carrier ratios. With steel in sector.endogenous_sectors (empty by default, see steel-routes-endogenous and the method industry-routes-endogenous) build_industrial_energy_demand_per_node zeroes the "Integrated steelworks" and "DRI + Electric arc" sector ratios and the steel block of add_industry puts primary steel on the network as a per-node steel load in tonnes, met by competing BOF, H2-DRI and gas-DRI + EAF links; industry.DRI_fraction is then dormant for primary steel (St_primary_fraction still sizes the load) and secondary "Electric arc" steel stays an exogenous electricity demand. No total-steel-demand scaling factor exists (unlike aviation/HVC demand factors). No scrap availability constraint in either mode.
