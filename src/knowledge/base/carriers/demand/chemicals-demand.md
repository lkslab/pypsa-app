---
id: chemicals-demand
title: Chemicals industry demand (basic chemicals, ammonia, HVC, methanol, chlorine,
  pharma)
summary: 'Energy and feedstock demand of the chemical and petrochemical industry —
  ammonia (Haber-Bosch), high-value chemicals/plastics (HVC, naphtha feedstock), methanol,
  chlorine, other and pharmaceutical chemicals — with process and feedstock emissions.

  '
when_to_use:
- add chemical industry / petrochemical demand
- ammonia demand, green ammonia, Haber-Bosch, fertiliser production
- plastics / high value chemicals / HVC / naphtha feedstock
- steam cracker, olefins, ethylene demand
- methanol demand in industry
- chlorine / chlor-alkali electricity demand
- plastic recycling (mechanical / chemical) scenarios
- pharma / pharmaceutical industry energy
- industrial feedstock emissions
- 'known in pypsa-eur as: industry methanol, non-sequestered HVC, HVC to air, methanol-to-olefins/aromatics'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - 'chemicals modelled as individual product processes with tonnage drivers: ammonia,
    chlorine, adipic acid, carbon black, soda ash etc., not one aggregate'
  - feedstock (non-energy) use separated from energy use per process
  - temperature-banded process heat allows fuel switching per band — not represented
    in pypsa-eur, where each sector has a fixed carrier split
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
    provenance: scripts/build_industrial_production_per_country.py:separate_basic_chemicals;scripts/build_industry_sector_ratios.py:def
      chemicals_industry;scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_CPC_BC_E;scripts/build_industrial_production_per_country_tomorrow.py:HVC
      (mechanical recycling);scripts/build_industrial_distribution_key.py:prepare_gem_chemicals_database;scripts/prepare_sector_network.py:non-sequestered
      HVC;scripts/prepare_sector_network.py:def add_ammonia;scripts/prepare_sector_network.py:add_waste;scripts/prepare_sector_network.py:add_meoh_to_oa;scripts/add_existing_baseyear.py:add_existing_industry
  levers:
  - key: sector.ammonia
    effect: true/'regional'/false — NH3 as separate carrier with endogenous Haber-Bosch
      (regional = nodal NH3 buses); false converts ammonia demand to H2+electricity
      via electrolysis intensities.
    default: 'true'
    provenance: config/config.default.yaml:ammonia;scripts/prepare_sector_network.py:def
      add_ammonia;scripts/build_industry_sector_ratios.py:MWh_H2_per_tNH3_electrolysis
  - key: industry.MWh_NH3_per_tNH3
    effect: NH3 carrier demand per tonne ammonia (LHV) when ammonia is modelled explicitly.
    default: '5.166'
    provenance: config/config.default.yaml:MWh_NH3_per_tNH3;scripts/build_industry_sector_ratios.py:MWh_NH3_per_tNH3
  - key: industry.MWh_CH4_per_tNH3_SMR
    effect: Gas intensity of today's SMR ammonia, subtracted from basic-chemicals
      gas demand.
    default: '10.8'
    provenance: config/config.default.yaml:MWh_CH4_per_tNH3_SMR;scripts/build_industry_sector_ratios.py:MWh_CH4_per_tNH3_SMR
  - key: industry.MWh_H2_per_tNH3_electrolysis
    effect: H2 intensity of ammonia when sector.ammonia is false (exogenous electrolysis
      route).
    default: '5.93'
    provenance: config/config.default.yaml:MWh_H2_per_tNH3_electrolysis;scripts/build_industrial_energy_demand_per_country_today.py:MWh_H2_per_tNH3_electrolysis
  - key: industry.NH3_process_emissions
    effect: MtCO2/a of today's ammonia process emissions removed from the chemicals
      process-emission total.
    default: '24.5'
    provenance: config/config.default.yaml:NH3_process_emissions;scripts/build_industry_sector_ratios.py:NH3_process_emissions
  - key: industry.petrochemical_process_emissions
    effect: MtCO2/a booked as process emission from feedstock (steam cracker) instead
      of energy emissions.
    default: '25.5'
    provenance: config/config.default.yaml:petrochemical_process_emissions;scripts/build_industry_sector_ratios.py:petrochemical_process_emissions
  - key: industry.HVC_primary_fraction
    effect: Share of HVC from primary (naphtha) production per horizon.
    default: '{2020: 0.88, ..., 2050: 0.4}'
    provenance: config/config.default.yaml:HVC_primary_fraction;scripts/build_industrial_production_per_country_tomorrow.py:HVC_primary_fraction
  - key: industry.HVC_mechanical_recycling_fraction
    effect: Share of HVC from mechanical recycling per horizon (MWh_elec_per_tHVC_mechanical_recycling
      intensity).
    default: '{2020: 0.12, ..., 2050: 0.3}'
    provenance: config/config.default.yaml:HVC_mechanical_recycling_fraction;scripts/build_industrial_production_per_country_tomorrow.py:HVC_mechanical_recycling_fraction
  - key: industry.HVC_chemical_recycling_fraction
    effect: Share of HVC from chemical recycling per horizon (MWh_elec_per_tHVC_chemical_recycling
      intensity).
    default: '{2020: 0.0, ..., 2050: 0.2}'
    provenance: config/config.default.yaml:HVC_chemical_recycling_fraction;scripts/build_industrial_production_per_country_tomorrow.py:HVC_chemical_recycling_fraction
  - key: industry.HVC_environment_sequestration_fraction
    effect: Share of plastics carbon permanently lost to the environment (not returning
      as burnable HVC waste).
    default: '0.0'
    provenance: config/config.default.yaml:HVC_environment_sequestration_fraction;scripts/prepare_sector_network.py:HVC_environment_sequestration_fraction
  - key: sector.HVC_demand_factor
    effect: Scales the naphtha-for-industry (HVC feedstock) load directly in prepare_sector_network.
    default: '1.0'
    provenance: config/config.default.yaml:HVC_demand_factor;scripts/prepare_sector_network.py:HVC_demand_factor
  - key: industry.basic_chemicals_without_NH3_production_today
    effect: EU total (Mt) used as denominator to distribute HVC/chlorine/methanol
      production across countries.
    default: '69.0'
    provenance: config/config.default.yaml:basic_chemicals_without_NH3_production_today;scripts/build_industrial_production_per_country.py:basic_chemicals_without_NH3_production_today
  - key: industry.chlorine_production_today
    effect: EU chlorine production (Mt) — sets the chlorine tonnage and its subtraction
      from HVC energy.
    default: '9.58'
    provenance: config/config.default.yaml:chlorine_production_today;scripts/build_industrial_energy_demand_per_country_today.py:MWh_elec_per_tCl
  - key: industry.methanol_production_today
    effect: EU methanol production (Mt) — sets industry methanol demand (MWh_MeOH_per_tMeOH).
    default: '1.5'
    provenance: config/config.default.yaml:methanol_production_today;scripts/build_industrial_energy_demand_per_country_today.py:MWh_CH4_per_tMeOH
  - key: sector.methanol.meoh_to_oa
    effect: true adds methanol-to-olefins/aromatics (methanol to naphtha for industry,
      12.622 MWh naphtha per tonne HVC, with process emissions).
    default: 'false'
    provenance: config/config.default.yaml:meoh_to_oa;scripts/prepare_sector_network.py:add_meoh_to_oa
  boundary:
  - variant: scale plastics/HVC demand
    rung: L0
    note: sector.HVC_demand_factor (naphtha load) and/or industry.HVC_production_today.
  - variant: recycling-heavy plastics scenario
    rung: L0
    note: HVC_primary/mechanical/chemical fraction dicts.
  - variant: ammonia endogenous vs converted to H2+elec
    rung: L0
    note: sector.ammonia true/false; 'regional' for nodal NH3 buses (L1 value choice).
  - variant: country-specific chlorine/methanol production
    rung: L2
    note: proportional allocation in separate_basic_chemicals uses EU scalars; per-country
      data needs a script edit.
  - variant: endogenous process-heat supply for HVC
    rung: L0
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous): HVC
      and pharmaceutical heat is split into temperature bands with competing supply
      links (industry-process-heat-endogenous); the HVC recycling routes and the naphtha
      feedstock stay exogenous.'
  - variant: HVC from methanol (methanol-to-olefins/aromatics)
    rung: L0
    note: 'sector.methanol.meoh_to_oa: true'
  - variant: existing ammonia and methanol plants as brownfield
    rung: L0
    note: 'existing_capacities.industry_plants: true under foresight myopic or perfect:
      Haber-Bosch (with sector.ammonia) and fossil grey methanol plants from the GEM
      Global Chemicals Tracker; new grey (or blue) methanol is extendable with sector.methanol.grey_methanol
      / blue_methanol, at the same parameters'
  - variant: add a new named chemical product (e.g. adipic acid) as its own demand
    rung: L4
    note: needs a new production column + sector ratio + distribution key through
      the whole rule chain.
  where:
  - change: basic chemicals separation and production tonnage
    anchor: scripts/build_industrial_production_per_country.py:separate_basic_chemicals
    provenance: scripts/build_industrial_production_per_country.py:separate_basic_chemicals
  - change: per-tonne intensities of HVC/ammonia/chlorine/methanol
    anchor: scripts/build_industry_sector_ratios.py:chemicals_industry
    provenance: scripts/build_industry_sector_ratios.py:def chemicals_industry
  - change: naphtha load, feedstock emissions, HVC waste chain
    anchor: scripts/prepare_sector_network.py:add_industry (naphtha section); scripts/prepare_sector_network.py:add_waste
      (the waste bus)
    provenance: scripts/prepare_sector_network.py:process_co2_per_naphtha;scripts/prepare_sector_network.py:add_waste
  - change: NH3 supply components
    anchor: scripts/prepare_sector_network.py:add_ammonia
    provenance: scripts/prepare_sector_network.py:def add_ammonia
  - change: chemical/ammonia plant siting
    anchor: scripts/build_industrial_distribution_key.py (hotmaps Chemical industry
      + prepare_gem_chemicals_database)
    provenance: scripts/build_industrial_distribution_key.py:prepare_gem_chemicals_database;scripts/build_industrial_production_per_node.py:sector_mapping
  data_dependencies:
  - input: JRC-IDEES CHI sheets + energy balances (FC_IND_CPC_*)
    required_for: tonnage and today's energy
    availability: must be built (retrieved); EU27 native
  - input: USGS nitrogen statistics (rules.retrieve_nitrogen_statistics -> build_ammonia_production)
    required_for: per-country ammonia production
    availability: must be built (retrieved); 2018-2022 clamped
  - input: GEM Global Chemicals Tracker (rule retrieve_gem_gct)
    required_for: ammonia, methanol and HVC plant siting; existing Haber-Bosch and
      grey methanol plants
    availability: retrieved from the archive only (release november-2026-v1)
  - input: hotmaps industrial sites database
    required_for: chemical industry siting
    availability: must be built (retrieved); population fallback
  demand_dimensions:
    driver: kt/a production per product (Ammonia from USGS; HVC/Cl/MeOH proportional
      to non-NH3 basic chemicals) times MWh/t intensities
    spatial: hotmaps chemical-industry emission keys; GEM Global Chemicals Tracker
      capacities for ammonia, methanol and HVC; population fallback
    temporal: annual-constant loads
    scenario: per-horizon dicts (HVC fractions, sector_ratios_fraction_future) + scalar
      factors (HVC_demand_factor) per {planning_horizons}
---

## pypsa-eur

### Approach

Basic chemicals split into Ammonia, HVC, Chlorine and Methanol plus "Other chemicals" and "Pharmaceutical products etc.", each with production tonnage (kt/a), per-tonne energy/feedstock intensities, future HVC primary/mechanical-recycling/chemical-recycling split, naphtha feedstock loads with steam-cracker feedstock emissions, a non-sequestered HVC waste chain (by default its CO2 is emitted on the naphtha link; with industry.waste_to_energy, waste_to_energy_cc or endogenous cement a must-use generator on the waste bus burnt via "HVC to air", waste CHPs or cement kilns), an industry methanol load, and (with sector.ammonia) an NH3 carrier demand supplied by endogenous Haber-Bosch. sector.methanol.meoh_to_oa (off by default) adds methanol-to-olefins/aromatics links from the methanol bus to the naphtha-for-industry bus, so HVC feedstock can come from methanol. With existing_capacities.industry_plants (default false) under myopic or perfect foresight, today's Haber-Bosch (with sector.ammonia) and fossil grey methanol plants of the GEM Global Chemicals Tracker (build_industry_plants) enter as dated brownfield links in the first horizon; new grey methanol capacity is extendable with sector.methanol.grey_methanol (and blue methanol, its captured variant, with sector.methanol.blue_methanol), both off by default and sharing the existing plants' parameters (grey_methanol_attrs, fork commit f2bd0ecb).

### Mechanism

build_industrial_production_per_country reads JRC-IDEES CHI sheet basic chemicals tonnage and separate_basic_chemicals subtracts USGS ammonia (build_ammonia_production) then allocates HVC/Chlorine/Methanol proportionally using basic_chemicals_without_NH3_production_today, HVC_production_today, chlorine_production_today, methanol_production_today; build_industrial_production_per_country_tomorrow applies HVC_primary_fraction and the two recycling fractions; build_industry_sector_ratios:chemicals_industry builds MWh/t for HVC (naphtha feedstock, methane steam, electrified furnaces/cooling; NH3/ chlorine/methanol energy subtracted out), recycling routes (MWh_elec_per_tHVC_*), Ammonia (MWh_NH3_per_tNH3 as NH3 carrier if sector.ammonia, else MWh_H2_per_tNH3_electrolysis + MWh_elec_per_tNH3_electrolysis), Chlorine (MWh_elec_per_tCl and negative MWh_H2_per_tCl hydrogen byproduct) and Methanol (MWh_MeOH_per_tMeOH); today's demand comes from JRC energy-balance sheets FC_IND_CPC_BC_E/OC/PH incl. feedstock (FC_IND_CPC_NE) via build_industrial_energy_demand_per_country_today:separate_basic_chemicals, with SMR-based subtraction (MWh_CH4_per_tNH3_SMR, MWh_elec_per_tNH3_SMR); siting via hotmaps "Chemical industry" emissions keys, with dedicated Ammonia, Methanol and HVC keys from the GEM Global Chemicals Tracker capacities (prepare_gem_chemicals_database; a country without such plants keeps the Chemical industry key); prepare_sector_network:add_industry adds naphtha for industry (scaled by sector.HVC_demand_factor, feedstock emissions to process-emission buses), industry methanol, H2 for industry, NH3 load, and process emissions; add_waste the non-sequestered HVC generator and its outlets; add_ammonia builds Haber-Bosch, ammonia cracker and NH3 storage; add_meoh_to_oa (from add_methanol) the methanol route to naphtha.

### Not covered

Chlorine and methanol production stay proportional to non-ammonia basic chemicals (single EU-calibrated production_today scalars, not per-country statistics); no endogenous route choice between primary HVC and recycling (fractions are exogenous per horizon; only the primary feedstock can come endogenously from methanol, with meoh_to_oa); adipic acid and other FORECAST-level individual products are not separate demands.
