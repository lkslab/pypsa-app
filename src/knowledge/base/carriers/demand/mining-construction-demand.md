---
id: mining-construction-demand
title: Mining, quarrying & construction demand
summary: 'Industrial energy demand of the extractive and building-activity sectors
  — mining & quarrying and construction, dominated by motive power (diesel/electricity)
  and some process heat — and how it is quantified, located, projected and served
  in the model.

  '
when_to_use:
- add or change mining energy demand
- quarrying / extraction industry load
- construction sector energy
- mine electrification
- diesel use in mining and construction
- electricity demand of mines
- grow the mining sector in a scenario
- critical minerals mining load
- building sites energy demand
- decarbonise mining and construction
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - Mining/quarrying and construction as own subsectors rather than a non-specified
    aggregate
  - Cross-cutting technologies (motors, mobile machinery) as the dominant demand category
  - Temperature-banded process heat where present (e.g. asphalt, drying)
  - Efficiency-measure diffusion over time instead of a single best-in-class blend
    factor
  sources:
  - https://www.forecast-model.eu/
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_MQ_E;
      scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_CON_E; scripts/build_industrial_energy_demand_per_country_today.py:Other
      industrial sectors; scripts/build_industry_sector_ratios.py:other_industrial_sectors;
      scripts/prepare_sector_network.py:add_industry
  levers:
  - key: sector.industry
    effect: Master switch for industrial demand incl. the OIS aggregate holding mining
      & construction.
    default: 'true'
    provenance: config/config.default.yaml:industry; scripts/prepare_sector_network.py:options["industry"]
  - key: industry.sector_ratios_fraction_future
    effect: Per-year blend between today's OIS energy intensities and the electrified
      best-in-class ratio (which already electrifies diesel motors).
    default: '{2020: 0.0, 2025: 0.05, 2030: 0.2, 2035: 0.45, 2040: 0.7, 2045: 0.85,
      2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: industry.reference_year
    effect: JRC-IDEES year for today's energy demand and production index.
    default: '2023'
    provenance: config/config.default.yaml:reference_year; scripts/build_industrial_production_per_country.py:reference_year
  boundary:
  - variant: Endogenise process-heat supply of the OIS aggregate (incl. mining & construction
      share)
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): the
      OIS aggregate''s heat is split by the ''Other industrial sectors'' row of data/industry_heat_temperature_shares.csv
      (10/65/25% in <100 / 100-200 / 200-500 °C) into bands with competing supply
      links — industry-process-heat-endogenous.'
  - variant: Tune transformation speed
    rung: L1
    note: industry.sector_ratios_fraction_future.
  - variant: Scale the OIS aggregate (rough proxy for mining/construction growth)
    rung: L2
    note: No config key — add a scaling for the 'Other industrial sectors' column
      in build_industrial_production_per_country_tomorrow.py; mining cannot be scaled
      separately from construction and non-specified.
  - variant: Keep mining & quarrying and construction as separate subsectors
    rung: L4
    note: 'The fold happens in build_industrial_energy_demand_per_country_today (sel
      = Mining and quarrying + Construction + Non-specified summed into Other industrial
      sectors and dropped); undoing it means carrying the new subsector names through
      production (sect2sub/fields), sector ratios and the nodal scripts — multi-script
      plumbing, not a localised edit.

      '
  - variant: Mine-site spatial allocation or commodity-linked mining demand
    rung: L5
    note: Absent at any granularity; needs new data plus new subsector plumbing (see
      L4 entry) — no anchor exists today.
  where:
  - change: The mining/construction fold into OIS
    anchor: industrial_energy_demand_per_country in build_industrial_energy_demand_per_country_today.py
      (sel list summed into 'Other industrial sectors')
    provenance: scripts/build_industrial_energy_demand_per_country_today.py:Other
      industrial sectors; scripts/build_industrial_energy_demand_per_country_today.py:sector_sheets
  - change: OIS production trajectory
    anchor: rule build_industrial_production_per_country_tomorrow / its script
    provenance: scripts/build_industrial_production_per_country_tomorrow.py:industrial_production_per_country_tomorrow
  - change: OIS future intensity (incl. diesel-motor electrification assumption)
    anchor: other_industrial_sectors() in build_industry_sector_ratios.py
    provenance: scripts/build_industry_sector_ratios.py:other_industrial_sectors
  - change: Spatial allocation
    anchor: sector_mapping fallback to 'population' in build_industrial_production_per_node.py
      and build_industrial_energy_demand_per_node_today.py
    provenance: scripts/build_industrial_production_per_node.py:sector_mapping; scripts/build_industrial_energy_demand_per_node_today.py:population
  data_dependencies:
  - input: JRC-IDEES 2021/2023 EnergyBalance + Industry workbooks (rule retrieve_jrc_idees)
    required_for: today's demand (MQ/CON sheets), OIS production and ratios
    availability: exists by default via retrieval; EU27 detail, non-EU27 scaled by
      Eurostat ratios
  - input: Eurostat energy balances
    required_for: non-EU27 country scaling
    availability: exists by default via retrieval
  - input: Clustered population layout
    required_for: population-based spatial key
    availability: built by the workflow
  - input: Mine-site / commodity production data
    required_for: any subsector-resolved mining variant
    availability: absent
  demand_dimensions:
    driver: OIS physical output index x MWh/t OIS ratio (mining & construction energy
      embedded in the aggregate)
    spatial: Population key (OIS absent from hotmaps sector_mapping)
    temporal: Annual-constant loads (p_set = annual/nhours)
    scenario: planning_horizons drives sector_ratios_fraction_future interpolation;
      OIS production constant across horizons
---

## pypsa-eur

### Approach

Mining & quarrying and construction energy is included, but NOT as separate subsectors: their JRC-IDEES energy balances are read and then folded together with 'Non-specified' into the aggregate 'Other industrial sectors', which carries an output index, country energy intensities and population-based spatial allocation.

### Mechanism

build_industrial_energy_demand_per_country_today reads JRC-IDEES sheets FC_IND_MQ_E (Mining and quarrying) and FC_IND_CON_E (Construction), then sums them with FC_IND_NSP_E (Non-specified) into 'Other industrial sectors' and drops the individual columns. From there the OIS aggregate follows the standard chain: build_industrial_production_per_country reads 'Physical output (index)' from the OIS Industry sheet; build_industry_sector_ratios.other_industrial_sectors builds the future best-in-class intensity (process heating, drying, cooling and diesel motors electrified, steam to biomass); build_industry_sector_ratios_intermediate blends via industry.sector_ratios_fraction_future. Production is unchanged into the future. OIS is not in the hotmaps sector_mapping, so it is population-distributed, and add_industry turns it into constant exogenous loads.

### Not covered

Mining and construction cannot be steered individually — no per-subsector production, growth, intensity or spatial handle exists once they are folded into 'Other industrial sectors'; no mine-site or commodity representation; diesel motors are only visible inside the future OIS ratio (electrified by assumption); no route-switching key; temperature-resolved process heat only with sector.industry_heat.enable, otherwise fuel switching is only reachable through the exogenous future OIS ratio; loads are annual-constant.
