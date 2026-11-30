---
id: demand-spatial-disaggregation
title: Spatial disaggregation of demand to nodes
summary: How country-level demand totals and profiles are split across network buses
  — GDP/population keys, industrial site databases, port/airport locations, and population
  layouts.
when_to_use:
- where does the demand sit on the network
- distribute / allocate load to buses or regions
- demand in the wrong place / city has too little load
- put industry demand at actual plant locations
- GDP vs population weighting of load
- port or airport demand location
- regional demand shares
- nodal distribution key
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_electricity_demand_base.py:nuts3_distribution_keys ;
      scripts/build_electricity_demand_base.py:energy_atlas_distribution_keys ; scripts/build_industry_plants.py:map_to_regions
      ; rules/build_sector.smk:build_industry_plants ; scripts/build_industrial_distribution_key.py:prepare_hotmaps_database
      ; scripts/build_shipping_demand.py:properties_outflows ; scripts/build_population_weighted_energy_totals.py:pop_layout.fraction
  levers:
  - key: load.distribution_key
    effect: 'Weights of the NUTS3 GDP/pop electricity key; caveat: code reads keys
      ''gdp'' and ''pop'', while the shipped default provides ''gdp'' and ''population'',
      so only gdp takes effect until a ''pop'' key is supplied.'
    default: '{gdp: 0.6, population: 0.4}'
    provenance: config/config.default.yaml:distribution_key ; scripts/build_electricity_demand_base.py:nuts3_distribution_keys
  - key: load.substation_only
    effect: Allocates load only to regions of buses flagged substation_lv.
    default: 'true'
    provenance: config/config.default.yaml:substation_only ; scripts/build_electricity_demand_base.py:substation_only
  - key: industry.hotmaps_locate_missing
    effect: Geocodes Hotmaps sites lacking coordinates via Nominatim before building
      industry keys.
    default: 'false'
    provenance: config/config.default.yaml:hotmaps_locate_missing ; scripts/build_industrial_distribution_key.py:locate_missing_industrial_sites
  boundary:
  - variant: Adjust GDP weight of the electricity key
    rung: L0
    note: load.distribution_key.gdp; to change the pop weight add a 'pop' entry (the
      'population' key is not read) — effectively L1 with that caveat.
  - variant: Use raster-based keys outside EU27
    rung: L2
    note: energy_atlas_distribution_keys skips countries not in EU27; extending needs
      another raster and a small edit in build_electricity_demand_base.py.
  - variant: Custom industrial site database
    rung: L3
    note: No custom-file switch; replace/patch the hotmaps input of rule build_industrial_distribution_key
      (or the GEM tracker files).
  - variant: Different key for a specific sector demand (e.g. services by floor area)
    rung: L2
    note: build_population_weighted_energy_totals applies pop fraction wholesale;
      a per-column key needs an edit there.
  - variant: Move shipping demand to specific ports
    rung: L3
    note: Port outflows come from the world port index attributes; supply an edited
      ports file to rule build_shipping_demand.
  where:
  - change: Electricity key priority chain (raster > GB stats > NUTS3)
    anchor: scripts/build_electricity_demand_base.py function upsample_load (rule
      build_electricity_demand_base)
    provenance: scripts/build_electricity_demand_base.py:upsample_load ; rules/build_electricity.smk:rule
      build_electricity_demand_base
  - change: Industry site keys
    anchor: scripts/build_industrial_distribution_key.py function build_nodal_distribution_key
      (rule build_industrial_distribution_key)
    provenance: scripts/build_industrial_distribution_key.py:build_nodal_distribution_key
      ; rules/build_sector.smk:rule build_industrial_distribution_key
  - change: Population weighting of sector totals
    anchor: scripts/build_population_weighted_energy_totals.py (rule build_population_weighted_energy_totals)
    provenance: rules/build_sector.smk:rule build_population_weighted_energy_totals
  - change: Shipping port allocation
    anchor: scripts/build_shipping_demand.py (rule build_shipping_demand)
    provenance: rules/build_sector.smk:rule build_shipping_demand
  data_dependencies:
  - input: JRC energy-atlas electricity consumption raster (EU27)
    required_for: Raster-based electricity key
    availability: exists by default (retrieve rule); EU27 only
  - input: DESNZ local-authority consumption workbook + ONS LAD boundaries
    required_for: GB electricity key
    availability: exists by default (retrieve rules)
  - input: NUTS3 shapes with gdp/pop attributes
    required_for: Fallback electricity key and industry population column
    availability: exists by default (resources nuts3_shapes)
  - input: Hotmaps industrial sites, GEM steel/cement/chemicals trackers, refinery
      list
    required_for: Industry keys
    availability: exists by default (retrieve rules); Europe coverage
  - input: GEM Global Iron and Steel Tracker (plant and iron unit data), Global Cement
      and Concrete Tracker, Global Chemicals Tracker
    required_for: existing plant sites for the brownfield steel, cement, ammonia and
      methanol links (existing_capacities.industry_plants, myopic/perfect only)
    availability: retrieved from the archive only (retrieve_gem_gspt, retrieve_gem_gcct,
      retrieve_gem_gct); built by rule build_industry_plants
  - input: World port index with outflow attributes
    required_for: Shipping demand allocation
    availability: exists by default (input of rule build_shipping_demand)
  demand_dimensions:
    driver: Keys derive from consumption rasters, official statistics, site emissions/capacities,
      port outflows, population
    spatial: 'Electricity: raster (EU27) / LAD stats (GB) / NUTS3 gdp-pop; sectors:
      population fraction; industry: Hotmaps+GEM sites; shipping: port outflows'
    temporal: Keys are static per run
    scenario: Keys constant across planning horizons; only totals change
---

## pypsa-eur

### Approach

(1) Electricity: build_electricity_demand_base combines three keys with priority — JRC energy-atlas electricity-consumption raster for EU27 countries (energy_atlas_distribution_keys), UK local-authority consumption statistics for GB (gb_distribution_keys), and a NUTS3 GDP/population key elsewhere (nuts3_distribution_keys, weights from load.distribution_key). (2) Sector totals: rule build_population_weighted_energy_totals multiplies country totals by pop_layout.fraction. (3) Industry: rule build_industrial_distribution_key builds per-subsector keys from Hotmaps industrial sites (emission-weighted, prepare_hotmaps_database) supplemented by the GEM steel, cement and chemicals plant trackers and refineries (prepare_gem_steel_database, prepare_gem_cement_database, prepare_gem_chemicals_database for ammonia, methanol and HVC); build_industrial_energy_demand_per_node multiplies nodal production by sector energy ratios. With existing_capacities.industry_plants under foresight myopic or perfect, a second, plant-level siting places the brownfield industry links: rule build_industry_plants assigns each operating blast furnace and direct reduction furnace of the GEM Global Iron and Steel Tracker, each integrated plant of the GEM cement tracker and each ammonia and fossil methanol plant of the GEM Global Chemicals Tracker to its nearest onshore region within 100 km (industry_plants.csv); the route demand itself still follows the distribution keys. (4) Shipping: rule build_shipping_demand assigns international navigation demand to nodes by port outflow volumes (sjoin_nearest on the world port index, properties_outflows). (5) Transport: car stock split by population (build_nodal_transport_data).

### Mechanism

For the electricity NUTS3 key the code reads gdp_weight = distribution_key.get("gdp", 0.6) and pop_weight = distribution_key.get("pop", 0.4) — note the default config spells the second key "population", which the code does not read, so out of the box only the gdp weight is configurable and the pop weight stays at its 0.4 fallback unless a "pop" key is added to load.distribution_key. Keys are combined per country and renormalised (GB mix of LAD + NUTS3 for Northern Ireland).

### Not covered

The energy-atlas raster covers EU27 only (non-EU countries fall through to NUTS3 GDP/pop); heat and most sector demands are population-weighted with no urban-density option at this step; no per-carrier custom key config — alternative keys mean new data or code.
