---
id: industrial-feedstocks-nonenergy
title: Industrial feedstocks and non-energy demand (naphtha/HVC, ammonia)
summary: 'Fuels consumed as raw material rather than for energy — naphtha for high-value
  chemicals (plastics), natural gas / hydrogen for ammonia synthesis, methanol and
  chlorine chemistry — where the carbon/hydrogen ends up in products, not (immediately)
  in the flue gas.

  '
when_to_use:
- naphtha demand for plastics
- high value chemicals HVC
- non-energy use of fuels
- ammonia feedstock / fertilizer industry demand
- green ammonia for industry
- petrochemical feedstock
- plastics recycling impact on oil demand
- methanol or chlorine industry demand
- where does industrial oil demand go
- 'known in pypsa-eur as: H2 for industry, naphtha for industry'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST resolves feedstock-heavy products explicitly among its 60+ products/processes
    — ammonia, adipic acid, chlorine — driven by physical production tonnages (PRODCOM/UN
    statistics).
  - Non-energy/feedstock use is separated from energetic use per process, so route
    switches (e.g. green ammonia) change feedstock and energy demand consistently.
  - More than 10 energy carriers are tracked, letting naphtha, methane-as-feedstock
    and hydrogen be distinct.
  - Process-specific technologies (e.g. steam crackers, Haber-Bosch) are distinguished
    from cross-cutting ones, with data from IPPC BREF studies.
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
    provenance: scripts/prepare_sector_network.py:naphtha for industry; scripts/prepare_sector_network.py:process
      emission from feedstock; scripts/prepare_sector_network.py:non-sequestered HVC;
      scripts/prepare_sector_network.py:add_waste; scripts/prepare_sector_network.py:add_meoh_to_oa;
      scripts/build_industrial_production_per_country.py:separate_basic_chemicals;
      scripts/build_industry_sector_ratios.py:MWh_CH4_per_tNH3_SMR
  levers:
  - key: sector.HVC_demand_factor
    effect: Directly scales the naphtha-for-industry load (warning logged when !=
      1).
    default: '1.0'
    provenance: config/config.default.yaml:HVC_demand_factor; scripts/prepare_sector_network.py:HVC_demand_factor
  - key: industry.HVC_primary_fraction
    effect: Per-year share of HVC from primary (naphtha) route — the main naphtha-demand
      decarbonisation lever.
    default: 0.88 (2020) falling to 0.4 (2050)
    provenance: config/config.default.yaml:HVC_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:HVC_primary_fraction
  - key: industry.HVC_mechanical_recycling_fraction
    effect: Share of HVC via mechanical recycling (electricity at MWh_elec_per_tHVC_mechanical_recycling).
    default: 0.12 (2020) rising to 0.3 (2050)
    provenance: config/config.default.yaml:HVC_mechanical_recycling_fraction; scripts/build_industrial_production_per_country_tomorrow.py:HVC_mechanical_recycling_fraction
  - key: industry.HVC_chemical_recycling_fraction
    effect: Share of HVC via chemical recycling.
    default: 0.0 (2020) rising to 0.2 (2050)
    provenance: config/config.default.yaml:HVC_chemical_recycling_fraction; scripts/build_industrial_production_per_country_tomorrow.py:HVC_chemical_recycling_fraction
  - key: industry.HVC_environment_sequestration_fraction
    effect: Fraction of plastic carbon never returning to the atmosphere (landfill)
      — shrinks the non-sequestered HVC generator on the waste bus.
    default: '0.0'
    provenance: config/config.default.yaml:HVC_environment_sequestration_fraction;
      scripts/prepare_sector_network.py:HVC_environment_sequestration_fraction
  - key: industry.waste_to_energy
    effect: Builds the waste sector and adds waste CHP links burning the waste bus
      (non-sequestered HVC, plus MSW with sector.municipal_solid_waste) for power+district
      heat (industry.waste_to_energy_cc adds the CC variant).
    default: 'false'
    provenance: config/config.default.yaml:waste_to_energy; scripts/prepare_sector_network.py:waste
      CHP
  - key: sector.methanol.meoh_to_oa
    effect: 'true adds methanol-to-olefins/aromatics: methanol to naphtha for industry,
      with its process emissions, competing with fossil naphtha.'
    default: 'false'
    provenance: config/config.default.yaml:meoh_to_oa; scripts/prepare_sector_network.py:add_meoh_to_oa
  - key: sector.ammonia
    effect: true/'regional' = explicit NH3 carrier demand + Haber-Bosch economy; false
      = ammonia energy folded into chemicals as H2+electricity.
    default: 'true'
    provenance: config/config.default.yaml:ammonia; scripts/build_industrial_energy_demand_per_country_today.py:endogenous_ammonia
  - key: industry.MWh_NH3_per_tNH3
    effect: 'NH3 energy content converting ammonia tonnage to the NH3 load (siblings:
      MWh_CH4_per_tNH3_SMR, MWh_elec_per_tNH3_SMR, MWh_H2_per_tNH3_electrolysis, MWh_elec_per_tNH3_electrolysis).'
    default: '5.166'
    provenance: config/config.default.yaml:MWh_NH3_per_tNH3; scripts/build_industrial_energy_demand_per_country_today.py:MWh_NH3_per_tNH3
  - key: sector.regional_oil_demand
    effect: Nodal vs single-EU naphtha (and other oil) demand buses.
    default: 'true'
    provenance: config/config.default.yaml:regional_oil_demand; scripts/prepare_sector_network.py:regional_oil_demand
  - key: industry.HVC_production_today
    effect: 'MtHVC/a baseline used when separating basic chemicals (siblings: basic_chemicals_without_NH3_production_today,
      chlorine_production_today, methanol_production_today).'
    default: '52.0'
    provenance: config/config.default.yaml:HVC_production_today; scripts/build_industrial_production_per_country.py:HVC_production_today
  boundary:
  - variant: scale HVC/naphtha demand
    rung: L0
    note: sector.HVC_demand_factor.
  - variant: shift plastics to recycling routes across years
    rung: L1
    note: the three HVC route-fraction dicts.
  - variant: green vs grey ammonia competition
    rung: L0
    note: 'endogenous already — Haber-Bosch vs SMR routes compete given sector.ammonia:
      true.'
  - variant: country-specific HVC production baseline
    rung: L3
    note: production separation uses EU-level *_production_today totals distributed
      proportionally; per-country overrides need edited production data (or L2 in
      separate_basic_chemicals).
  - variant: bio-naphtha or e-naphtha supply routes
    rung: L2
    note: 'supply-side: the naphtha bus already exists; add links from biomass/FT
      — several exist via Fischer-Tropsch feeding spatial.oil.'
  - variant: methanol-based HVC (methanol-to-olefins/aromatics)
    rung: L0
    note: 'sector.methanol.meoh_to_oa: true — the link draws from the methanol bus
      onto the naphtha-for-industry bus at 12.622 MWh naphtha per tonne HVC'
  - variant: endogenous HVC production siting/relocation
    rung: L5
    note: production tonnages are exogenous inputs; endogenising means new production
      components and re-expressing demand in tonnes.
  where:
  - change: naphtha load, feedstock-emission link, HVC waste chain
    anchor: add_industry in prepare_sector_network (naphtha for industry); add_waste
      (non-sequestered HVC generator; HVC to air; waste CHP)
    provenance: scripts/prepare_sector_network.py:add_industry; scripts/prepare_sector_network.py:add_waste;
      scripts/prepare_sector_network.py:HVC to air
  - change: basic-chemicals separation (ammonia/chlorine/methanol/HVC)
    anchor: separate_basic_chemicals in build_industrial_production_per_country
    provenance: scripts/build_industrial_production_per_country.py:separate_basic_chemicals
  - change: future route fractions
    anchor: rule build_industrial_production_per_country_tomorrow
    provenance: rules/build_sector.smk:rule build_industrial_production_per_country_tomorrow;
      scripts/build_industrial_production_per_country_tomorrow.py:HVC_primary_fraction
  - change: feedstock intensities per tonne
    anchor: chemicals_industry in build_industry_sector_ratios
    provenance: scripts/build_industry_sector_ratios.py:chemicals_industry
  - change: ammonia production data
    anchor: rule build_ammonia_production (USGS)
    provenance: rules/build_sector.smk:rule build_ammonia_production; scripts/build_ammonia_production.py:usgs
  data_dependencies:
  - input: USGS ammonia production (ammonia_production.csv)
    required_for: ammonia tonnage baseline
    availability: must be built (retrieved)
  - input: JRC-IDEES chemicals sheets
    required_for: naphtha/HVC intensities
    availability: must be built (retrieved); EU-focused
  - input: Hotmaps industrial sites + GEM Global Chemicals Tracker (ammonia, methanol
      and HVC keys)
    required_for: nodal placement of chemicals/ammonia demand
    availability: exists by default / retrieved; EU coverage
  - input: technology-data rows (Fischer-Tropsch, waste CHP, Haber-Bosch, ammonia
      cracker)
    required_for: feedstock supply and waste chain
    availability: exists by default via costs pipeline
  demand_dimensions:
    driver: kt/a HVC/ammonia/chlorine/methanol production (JRC-IDEES + USGS) x MWh-feedstock/t
      intensities; route fractions reshape it per year
    spatial: Hotmaps/GEM/ammonia-plant distribution keys; regional_oil_demand toggles
      nodal vs EU-wide naphtha buses
    temporal: flat annual/nhours loads; HVC waste store enforces carbon closure by
      the last snapshot
    scenario: per-year dicts (HVC fractions, sector_ratios_fraction_future) keyed
      by planning_horizons
---

## pypsa-eur

### Approach

Covered end-to-end. Naphtha: per-node "naphtha for industry" load (HVC production x MWh naphtha/t from JRC-IDEES), scaled by sector.HVC_demand_factor; the supply link books steam-cracker feedstock emissions (process emission from feedstock / naphtha ratio) to the process-emissions bus, while the product carbon, less the HVC_environment_sequestration_fraction withheld as landfilled plastic, is by default released directly at the naphtha link. With industry.waste_to_energy, industry.waste_to_energy_cc or "cement" in sector.endogenous_sectors (all off by default) the waste sector takes it instead: a "non-sequestered HVC" Generator on the waste bus (one EU bus unless sector.waste_spatial) whose energy must be used within the year (e_sum_min = e_sum_max), via "HVC to air", waste CHP / waste CHP CC or the cement kiln. With sector.methanol.meoh_to_oa (off by default) a "methanol-to-olefins/aromatics" link from the methanol bus serves the naphtha-for-industry bus as an alternative HVC feedstock. Ammonia: with sector.ammonia, demand is an NH3 carrier load, supplied by endogenous Haber-Bosch / cracked or imported ammonia; intensities via industry.MWh_* keys. Chlorine and methanol are carved out of basic chemicals with their own MWh_elec/MWh_H2/MWh_CH4 intensities; industrial coal+coke and "industry methanol" loads complete the non-energy picture.

### Mechanism

build_industrial_production_per_country separates basic chemicals into ammonia (USGS tonnages), chlorine, methanol, HVC (separate_basic_chemicals); _tomorrow applies HVC primary/mechanical/ chemical recycling fractions; build_industry_sector_ratios sets naphtha/ammonia/methanol intensity rows per tonne; prepare_sector_network.add_industry builds the loads, feedstock emission link and NH3 load; add_waste the HVC waste chain on the waste bus; add_meoh_to_oa (from add_methanol) the methanol route to naphtha.

### Not covered

Plastic waste trade and cascading recycling quality are not modelled; feedstock demand follows exogenous production tonnages (no endogenous HVC production relocation); naphtha is a single commodity (no LPG/ethane split).
