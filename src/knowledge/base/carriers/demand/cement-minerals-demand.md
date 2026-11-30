---
id: cement-minerals-demand
title: Cement & non-metallic minerals demand (cement, lime, glass, ceramics)
summary: 'Energy demand and limestone-calcination process emissions of the non-metallic
  minerals industry — cement/clinker kilns, ceramics & bricks, glass melting — sited
  at plant locations and dominated by high-temperature process heat.

  '
when_to_use:
- add cement industry demand / clinker production
- cement process emissions, calcination CO2, limestone
- carbon capture at cement plants
- glass production energy / glass furnaces
- ceramics, bricks, lime kilns
- non-metallic minerals sector
- electrify cement kilns / high temperature process heat in minerals
- where are cement plants located
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - clinker is the modelled process (tonnage driver), cement follows via clinker share
    — matching the GCCT clinker-capacity siting in pypsa-eur
  - flat glass vs container glass as separate processes with distinct intensities
    (both folded into one Glass production product in pypsa-eur)
  - lime and bricks as own processes with calcination emissions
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
    provenance: 'scripts/build_industrial_production_per_country.py:Cement (kt);scripts/build_industry_sector_ratios.py:def
      nonmetalic_mineral_products;scripts/build_industry_sector_ratios.py:Cement:
      Clinker production (kilns);scripts/build_industrial_energy_demand_per_country_today.py:FC_IND_NMM_CM_E;scripts/build_industrial_distribution_key.py:prepare_gem_cement_database;scripts/build_industrial_distribution_key.py:clinker_cement_ratio;scripts/prepare_sector_network.py:process
      emissions CC;scripts/prepare_sector_network.py:cement_kiln_parameters;scripts/build_industrial_energy_demand_per_node.py:ENDOGENOUS_SUBSECTORS'
  levers:
  - key: industry.sector_ratios_fraction_future
    effect: Interpolates cement/ceramics/glass MWh/t from today's country values to
      best-in-class future ratios per horizon.
    default: '{2020: 0.0, ..., 2050: 1.0}'
    provenance: config/config.default.yaml:sector_ratios_fraction_future;scripts/build_industry_sector_ratios_intermediate.py:fraction_future
  - key: industry.reference_year
    effect: JRC year for NMM production tonnage and today's intensities.
    default: '2023'
    provenance: config/config.default.yaml:reference_year;scripts/build_industrial_production_per_country.py:reference_year
  - key: industry.hotmaps_locate_missing
    effect: Geocode hotmaps sites without coordinates (affects glass/NMM siting completeness).
    default: 'false'
    provenance: config/config.default.yaml:hotmaps_locate_missing;scripts/build_industrial_distribution_key.py:hotmaps_locate_missing
  - key: sector.endogenous_sectors
    effect: 'With cement listed: cement becomes a per-node tonnage load met by cement
      kiln links at the exogenous Cement intensities, kiln fuel chosen among biomass,
      gas and waste, kiln CO2 vented or captured; with existing_capacities.industry_plants
      under myopic/perfect foresight the GEM cement plants enter as dated brownfield
      kilns.'
    default: '[]'
    provenance: config/config.default.yaml:endogenous_sectors;scripts/prepare_sector_network.py:cement_kiln_parameters;scripts/add_existing_baseyear.py:add_existing_industry
  boundary:
  - variant: endogenous kiln fuel choice (electrify / H2 / biomass per temperature
      band)
    rung: L0
    note: 'two ways. cement in sector.endogenous_sectors (see [[cement-routes-endogenous]]
      and the method [[industry-routes-endogenous]]): the cement kiln''s cement heat
      menu, solid biomass (under the biomass limit), gas and waste, the kiln CO2 vented
      or captured. Or, with only sector.industry_heat.enable: true (method industry-heat-endogenous),
      cement, ceramics and glass heat is split by the Fleiter et al. 2025 process
      shares, so kiln heat lands mostly in the heat500+ band where the sector.industry_heat.technologies
      for that band (gas and hydrogen by default) compete (industry-process-heat-endogenous);
      with both on, cement leaves the bands (no double count). No electric kiln either
      way.'
  - variant: electric or hydrogen kiln on the endogenous cement route
    rung: L2
    note: add a pass-through link onto the '<node> cement heat' bus in the cement
      block of add_industry, as 'cement heat gas' does; technology-data has no cost
      row for either, so a priced one needs data/custom_costs.csv rows too (L3); an
      electric calciner or plasma kiln as its own process (own capex, heat profile,
      CO2 stream) is bespoke (L5, see [[cement-routes-endogenous]])
  - variant: lower clinker-to-cement ratio (clinker substitution) on the endogenous
      cement route
    rung: L2
    note: the kiln takes energy and process CO2 per tonne of cement from the exogenous
      Cement ratios, so a lower clinker share needs a scaling in cement_kiln_parameters
      (scripts/prepare_sector_network.py); the technology-data 'cement finishing'
      clinker-input row (data/custom_costs.csv) only changes the kiln capex
  - variant: faster intensity improvement
    rung: L0
    note: industry.sector_ratios_fraction_future.
  - variant: scale cement production volume
    rung: L3
    note: no config factor — override resources/industrial_production_per_country.csv
      Cement column or add a factor in code.
  - variant: change clinker/cement ratio or grinding-plant treatment in siting
    rung: L2
    note: clinker_cement_ratio = 0.737 and the 10% grinding proxy are hardcoded in
      build_industrial_distribution_key.py.
  - variant: change per-tonne intensity/electrification assumptions
    rung: L2
    note: nonmetalic_mineral_products() JRC slicing in build_industry_sector_ratios.py.
  - variant: add lime as separate product
    rung: L4
    note: new production column + sector ratios + distribution mapping through the
      rule chain.
  where:
  - change: NMM production tonnage
    anchor: scripts/build_industrial_production_per_country.py (NMM fields)
    provenance: scripts/build_industrial_production_per_country.py:Ceramics & other
      NMM (kt bricks eq.)
  - change: cement/ceramics/glass MWh/t and process emissions
    anchor: scripts/build_industry_sector_ratios.py:nonmetalic_mineral_products
    provenance: scripts/build_industry_sector_ratios.py:def nonmetalic_mineral_products
  - change: GEM cement tracker siting
    anchor: rule build_industrial_distribution_key -> prepare_gem_cement_database
      (input gem_gcpt)
    provenance: rules/build_sector.smk:gem_gcpt;scripts/build_industrial_distribution_key.py:prepare_gem_cement_database
  - change: process emissions + cement capture on network
    anchor: scripts/prepare_sector_network.py:add_industry (process emissions CC)
    provenance: scripts/prepare_sector_network.py:process emissions CC
  - change: endogenous cement route (kiln, kiln fuels, vent and capture)
    anchor: scripts/prepare_sector_network.py:add_industry (cement block) and cement_kiln_parameters;
      existing kilns in scripts/add_existing_baseyear.py:add_existing_industry
    provenance: scripts/prepare_sector_network.py:cement_kiln_parameters;scripts/add_existing_baseyear.py:add_existing_industry;rules/build_sector.smk:build_industry_plants
  data_dependencies:
  - input: JRC-IDEES NMM Industry + EnergyBalance sheets
    required_for: tonnage and intensities
    availability: must be built (retrieved); EU27 native, non-EU27 Eurostat-scaled
  - input: GEM Global Cement and Concrete Tracker xlsx (rules.retrieve_gem_cement_concrete_tracker)
    required_for: cement plant siting
    availability: must be built (retrieved)
  - input: hotmaps industrial sites (Glass, Non-metallic mineral products subsectors)
    required_for: glass/ceramics siting
    availability: must be built (retrieved); population fallback
  demand_dimensions:
    driver: kt/a per product (Cement, Ceramics & other NMM in bricks eq., Glass) times
      MWh/t and tCO2/t ratios
    spatial: GEM GCCT clinker capacities for cement; hotmaps emissions for glass/NMM;
      population fallback
    temporal: annual-constant loads
    scenario: per-horizon sector_ratios_fraction_future; production tonnage constant
      across horizons
---

## pypsa-eur

### Approach

Cement, "Ceramics & other NMM" and Glass production as separate products with kt/a tonnage per country from JRC-IDEES NMM sheet, per-tonne energy intensities that keep clinker kilns on methane (>1400 C) while electrifying ceramics and glass, limestone-calcination process emissions per tonne, cement siting from the GEM Global Cement and Concrete Tracker (clinker capacities, integrated vs grinding plants).

### Mechanism

build_industrial_production_per_country reads NMM sheet fields "Cement (kt)", "Ceramics & other NMM (kt bricks eq.)", "Glass production  (kt)"; build_industry_sector_ratios: nonmetalic_mineral_products keeps "Cement: Clinker production (kilns)" on methane/biomass and electrifies ceramics (microwave drying/electric kiln) and glass (electric melting tank), with process emissions per tonne from JRC emission rows (calcination CaCO3 -> CaO + CO2); build_industrial_energy_demand_per_country_today uses sheets FC_IND_NMM_CM_E / FC_IND_NMM_CR_E / FC_IND_NMM_GL_E; build_industrial_distribution_key:prepare_gem_cement_database builds cement keys from GEM GCCT clinker capacities (clinker_cement_ratio 0.737, grinding plants at 10%), hotmaps sectors "Glass" and "Non-metallic mineral products" cover the other two; prepare_sector_network:add_industry places the annual-constant gas/biomass/electricity/heat loads, the process-emission loads and the "process emissions CC" link at cement capture cost. With cement in sector.endogenous_sectors (a list, empty by default; see cement-routes-endogenous and the method industry-routes-endogenous) build_industrial_energy_demand_per_node zeroes the Cement sector ratios (ENDOGENOUS_SUBSECTORS) and the cement block of add_industry puts cement on the network instead: a per-node cement load in tonnes met by a "<node> cement kiln" link that takes, per tonne of cement, the country's Cement fuel ratio as kiln heat, its electricity ratio and its process emission ratio (cement_kiln_parameters, so the calcination CO2 stays the JRC-IDEES value) and writes the CO2 onto a "cement emission" bus that is vented or, with industry.process_emissions_cc, captured by "<node> cement CC"; the kiln heat comes from a "cement heat" bus fed by solid biomass, gas or the non-sequestered HVC waste bus.

### Not covered

Lime is not a separate product (inside Ceramics & other NMM); clinker-substitution / SCM shares are fixed inside the distribution-key ratio and the JRC-IDEES intensities, not a demand lever in either mode (with the routes switch the "cement finishing" clinker-input row only scales the kiln capex); no electric or hydrogen kiln in either mode; no clinker or cement trade between nodes; no cement demand scaling factor (unlike HVC/ aviation); production volumes are frozen at the JRC reference year — no tomorrow-transformation exists for NMM products.
