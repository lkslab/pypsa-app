---
id: industrial-material-production-drivers
title: Industrial material production drivers (tonnes, routes, recycling)
summary: 'Driving industrial energy demand from physical production (tonnes of steel,
  cement, chemicals, paper...) with explicit production-route and recycling shares
  — the activity variable FORECAST-style models scale from, as opposed to extrapolating
  final-energy totals.

  '
when_to_use:
- steel / cement / chemicals production tonnages
- drive industry demand by production output
- recycling rates and secondary production shares
- primary vs secondary steel or aluminium
- industrial production scenarios
- material demand scenarios / material efficiency
- grow industry demand for a country
- reindustrialisation or deindustrialisation scenario
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST's activity drivers are physical production tonnages per product from
    PRODCOM/UN statistics — energy demand is derived, never extrapolated directly.
  - 60+ products/processes are resolved (clinker, flat & container glass, primary
    & secondary aluminium, oxygen & electric steel, coke, sinter, paper, ceramics,
    ammonia, adipic acid, chlorine), letting route and recycling shares be first-class
    scenario variables.
  - Route shifts interact with efficiency-measure diffusion and stock turnover, so
    tonnage scenarios and technology scenarios compose.
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://irees.de/wp-content/uploads/2020/06/1-031-16_Rehfeldt.pdf
  - https://github.com/fraunhofer-isi/forecast-sites
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industrial_production_per_country.py:industry_production_per_country;
      scripts/build_industrial_production_per_country_tomorrow.py:St_primary_fraction;
      scripts/build_industrial_production_per_node.py:build_nodal_industrial_production;
      scripts/build_industrial_energy_demand_per_node.py:nodal_production
  levers:
  - key: industry.St_primary_fraction
    effect: Per-year share of steel from primary production (rest = scrap EAF).
    default: 0.6 (2020) falling to 0.3 (2050)
    provenance: config/config.default.yaml:St_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:st_primary_fraction
  - key: industry.DRI_fraction
    effect: Per-year share of primary steel via (hydrogen-ready) DRI + Electric arc,
      using industry.H2_DRI and industry.elec_DRI intensities.
    default: 0 (2020) rising to 1 (2050)
    provenance: config/config.default.yaml:DRI_fraction; scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction
  - key: industry.Al_primary_fraction
    effect: Per-year share of aluminium from primary smelting (rest secondary/recycled).
    default: 0.4 (2020) falling to 0.2 (2050)
    provenance: config/config.default.yaml:Al_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:al_primary_fraction
  - key: industry.HVC_primary_fraction
    effect: HVC route share for primary (naphtha) production; with HVC_mechanical_recycling_fraction
      and HVC_chemical_recycling_fraction.
    default: 0.88 (2020) falling to 0.4 (2050)
    provenance: config/config.default.yaml:HVC_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:HVC_primary_fraction
  - key: industry.reference_year
    effect: Historical year the production baseline is taken for.
    default: '2023'
    provenance: config/config.default.yaml:reference_year; scripts/build_industrial_production_per_country.py:reference_year
  - key: industry.hotmaps_locate_missing
    effect: Geocode Hotmaps sites lacking coordinates instead of dropping them — affects
      where tonnage lands.
    default: 'false'
    provenance: config/config.default.yaml:hotmaps_locate_missing; scripts/build_industrial_distribution_key.py:hotmaps_locate_missing
  boundary:
  - variant: route/recycling scenario (more EAF, more plastics recycling)
    rung: L1
    note: the per-year fraction dicts.
  - variant: scale a sector's production for a scenario
    rung: L3
    note: no per-sector production scaler in config (only HVC_demand_factor at the
      load); edit the produced industrial_production_per_country csv or override it.
  - variant: material efficiency (fewer tonnes per service)
    rung: L3
    note: same as above — production csv is the entry point.
  - variant: new production route for an existing sector
    rung: L4
    note: new column through _tomorrow + a ratios column in build_industry_sector_ratios
      + distribution-key sector mapping.
  - variant: endogenous production siting / trade
    rung: L5
    note: requires production capacity components and material flows — none exist.
  where:
  - change: today's tonnage baseline
    anchor: rule build_industrial_production_per_country (industry_production_per_country,
      separate_basic_chemicals)
    provenance: rules/build_sector.smk:rule build_industrial_production_per_country;
      scripts/build_industrial_production_per_country.py:separate_basic_chemicals
  - change: route/recycling reshaping
    anchor: rule build_industrial_production_per_country_tomorrow
    provenance: rules/build_sector.smk:rule build_industrial_production_per_country_tomorrow
  - change: tonnage-to-node allocation
    anchor: rule build_industrial_distribution_key (prepare_hotmaps_database, prepare_gem_steel_database,
      prepare_ammonia_database); rule build_industrial_production_per_node
    provenance: scripts/build_industrial_distribution_key.py:prepare_hotmaps_database;
      scripts/build_industrial_production_per_node.py:build_nodal_industrial_production
  - change: tonnes -> energy conversion
    anchor: rule build_industrial_energy_demand_per_node (ratios x production)
    provenance: rules/build_sector.smk:rule build_industrial_energy_demand_per_node
  data_dependencies:
  - input: JRC-IDEES physical output sheets + Eurostat energy balances
    required_for: production per country
    availability: must be built (retrieved); EU-focused with non-EU28 fallbacks
  - input: USGS ammonia production
    required_for: ammonia tonnage
    availability: must be built (retrieved)
  - input: Hotmaps industrial sites database + GEM steel, cement and chemicals trackers
    required_for: distribution keys per sector
    availability: retrieved/exists by default; EU coverage
  - input: industry sector ratios (MWh/t)
    required_for: energy conversion
    availability: must be built (build_industry_sector_ratios chain)
  demand_dimensions:
    driver: kt/a production per sector and country, reshaped by route/recycling fraction
      dicts
    spatial: per-sector site keys (Hotmaps/GEM/ammonia plants), population fallback
      logic in the key builder
    temporal: flat annual/nhours loads derived from annual tonnage
    scenario: per-year route dicts keyed by planning_horizons; production baseline
      per industry.reference_year
---

## pypsa-eur

### Approach

Covered — the demand chain is tonnage-driven end to end. Today's kt/a production per country and sector comes from JRC-IDEES physical output (Eurostat energy-ratio fallback for non-EU28, BFE for CH), with basic chemicals separated into ammonia (USGS), chlorine, methanol, HVC. build_industrial_production_per_country_tomorrow reshapes it with route/recycling fractions: St_primary_fraction + DRI_fraction split steel into Integrated steelworks / DRI + Electric arc / Electric arc; Al_primary_fraction splits aluminium; HVC splits into primary / mechanical recycling / chemical recycling. With steel or cement in sector.endogenous_sectors (empty by default) the route shares stop being the only lever for steel and cement: primary steel (Integrated + DRI summed) and cement become per-node tonnage loads whose production routes the model picks (steel-routes-endogenous, cement-routes-endogenous); the tonnages themselves still come from this chain. build_industrial_production_per_node distributes tonnes via per-sector site keys; energy = tonnes x MWh/t sector ratios.

### Mechanism

rule chain build_industrial_production_per_country -> _per_country_tomorrow -> _per_node -> build_industrial_energy_demand_per_node (x ratios) -> add_industry loads. Route fractions are per-year config dicts resolved by planning_horizons.

### Not covered

Production volumes are exogenous (no endogenous relocation or elasticity to energy prices); material efficiency/substitution (less steel per car) has no lever — it must be edited into the production csv; sectors beyond the listed ones (e.g. new products) need new columns and ratios.
