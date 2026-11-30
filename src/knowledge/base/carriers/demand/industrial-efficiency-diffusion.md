---
id: industrial-efficiency-diffusion
title: Industrial efficiency measures, technology diffusion and stock turnover
summary: 'How industrial energy intensity improves over time — discrete energy-efficiency
  measures adopted at realistic diffusion speeds as the capital stock turns over —
  versus the smooth exogenous intensity paths energy system models typically assume.

  '
when_to_use:
- industrial energy efficiency improvements
- efficiency measures in industry
- technology diffusion / adoption rates
- stock turnover of industrial equipment
- how fast can industry electrify
- energy intensity trajectory for industry
- best available technology BAT uptake
- slow down or speed up industrial transition
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST represents energy-efficiency measures (EEMs) explicitly, with technology
    diffusion curves and stock turnover — intensity falls only as vintages retire
    and measures are adopted, not by assumption.
  - EEMs attach both to process-specific technologies and to cross-cutting ones (electric
    motors, steam & hot water systems, space heating, lighting), with technology data
    from IPPC BREF studies.
  - Because demand is driven by physical production tonnages (PRODCOM/UN) across 60+
    products, efficiency and activity effects are separable — the two things the CAGR-style
    shortcuts below conflate.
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
    provenance: scripts/build_industry_sector_ratios_intermediate.py:fraction_future;
      scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future;
      scripts/build_industrial_energy_demand_per_country_today.py:industrial_energy_demand_per_country
  levers:
  - key: industry.sector_ratios_fraction_future
    effect: Per-year weight on best-in-class ratios — the model's entire industrial-efficiency
      trajectory in one dict.
    default: 0.0 (2020), 0.2 (2030), 0.7 (2040), 1.0 (2050)
    provenance: config/config.default.yaml:sector_ratios_fraction_future; scripts/build_industry_sector_ratios_intermediate.py:sector_ratios_fraction_future
  - key: industry.St_primary_fraction
    effect: Steel route diffusion proxy (with DRI_fraction) — per-year hand-set adoption
      path.
    default: 0.6 (2020) falling to 0.3 (2050)
    provenance: config/config.default.yaml:St_primary_fraction; scripts/build_industrial_production_per_country_tomorrow.py:st_primary_fraction
  - key: industry.DRI_fraction
    effect: H2-DRI adoption path within primary steel.
    default: 0 (2020) rising to 1 (2050)
    provenance: config/config.default.yaml:DRI_fraction; scripts/build_industrial_production_per_country_tomorrow.py:dri_fraction
  - key: industry.HVC_mechanical_recycling_fraction
    effect: Recycling-technology adoption path for plastics (with HVC_chemical_recycling_fraction).
    default: 0.12 (2020) rising to 0.3 (2050)
    provenance: config/config.default.yaml:HVC_mechanical_recycling_fraction; scripts/build_industrial_production_per_country_tomorrow.py:HVC_mechanical_recycling_fraction
  boundary:
  - variant: faster/slower efficiency improvement
    rung: L1
    note: reshape the sector_ratios_fraction_future dict per year.
  - variant: sector-specific efficiency speeds
    rung: L2
    note: fraction_future is a single scalar per year across all sectors; per-sector
      weights need an edit in build_industry_sector_ratios_intermediate.
  - variant: different best-in-class endpoint (e.g. less electrified future ratios)
    rung: L2
    note: edit the electrification assumptions in the sector functions of build_industry_sector_ratios.
  - variant: endogenous heat-tech uptake in industry with a diffusion-speed brake
    rung: L1
    note: 'sector.industry_heat.enable: true (method industry-heat-endogenous) gives
      the covered sectors competing heat links (industry-process-heat-endogenous);
      sector.limit_max_growth is then the blunt per-carrier growth brake and sector.industry_heat.min_part_load
      the part-load floor. Note those sectors drop the fraction_future blend (today''s
      intensities).'
  - variant: explicit EEM catalogue with stock turnover and vintage retirement
    rung: L5
    note: 'honest answer: not implementable by config or data — needs a vintage-tracked
      demand-side model (FORECAST soft-link) or bespoke myopic-foresight components
      per industry.'
  where:
  - change: the interpolation itself
    anchor: rule build_industry_sector_ratios_intermediate
    provenance: scripts/build_industry_sector_ratios_intermediate.py:build_industry_sector_ratios_intermediate;
      rules/build_sector.smk:rule build_industry_sector_ratios
  - change: today's ratios (starting point)
    anchor: rule build_industrial_energy_demand_per_country_today
    provenance: rules/build_sector.smk:rule build_industrial_energy_demand_per_country_today;
      scripts/build_industrial_energy_demand_per_country_today.py:industrial_energy_demand_per_country
  - change: best-in-class endpoint ratios
    anchor: sector functions in build_industry_sector_ratios
    provenance: scripts/build_industry_sector_ratios.py:chemicals_industry
  - change: route-share diffusion proxies
    anchor: rule build_industrial_production_per_country_tomorrow
    provenance: rules/build_sector.smk:rule build_industrial_production_per_country_tomorrow
  - change: per-carrier growth brake
    anchor: sector.limit_max_growth config
    provenance: config/config.default.yaml:limit_max_growth
  data_dependencies:
  - input: JRC-IDEES (today's demand and physical output for ratios)
    required_for: today endpoint of the interpolation
    availability: must be built (retrieved); EU-focused
  - input: best-in-class intensity assumptions
    required_for: future endpoint
    availability: exists by default — encoded in build_industry_sector_ratios code,
      not data
  - input: EEM/diffusion datasets (measure costs, adoption curves)
    required_for: L5 explicit diffusion modelling
    availability: absent
  demand_dimensions:
    driver: intensity (MWh/t) interpolated between today and best-in-class; activity
      from production tonnages
    spatial: efficiency applies uniformly across nodes (country-level ratios)
    temporal: flat loads; no efficiency effect on profiles
    scenario: sector_ratios_fraction_future and route dicts keyed by planning_horizons
      — the scenario IS the diffusion path
---

## pypsa-eur

### Approach

Not covered as diffusion/stock turnover. The crude proxy is exogenous ratio interpolation: build_industry_sector_ratios_intermediate blends today's per-country sector ratios (energy demand / production) with future best-in-class ratios via fraction_future = get(sector_ratios_fraction_future, year) — intensity = today x (1 - f) + future x f. The route-share dicts (St_primary_fraction, DRI_fraction, Al_primary_fraction, HVC recycling fractions) act as hand-set technology-diffusion proxies; with sector.endogenous_sectors (off by default) primary steel and cement leave them: BOF, gas-DRI and H2-DRI routes and kiln fuels compete on cost, DRI_fraction is dormant for primary steel, and under myopic foresight existing blast furnaces (existing_capacities.industry_plants) retire by vintage or announced year (steel-routes-endogenous, cement-routes-endogenous). Heat-supply technology inside industry is not an optimiser choice either by default: the carrier split follows the same exogenous blend; with sector.industry_heat.enable the covered sectors leave that blend and their heat supply becomes a model choice per temperature band.

### Mechanism

build_industrial_energy_demand_per_country_today derives today's country ratios; build_industry_sector_ratios the future best-in-class (largely electrified) ratios; _intermediate interpolates per planning_horizons; production tomorrow applies route shares; product = the per-node demand file.

### Not covered

No vintage/stock model, no adoption-cost curves, no diffusion-speed constraints (a 2035 fraction_future of 1.0 would instantly retool all industry), no EEM catalogue. Efficiency is a scenario input, not a model outcome.
