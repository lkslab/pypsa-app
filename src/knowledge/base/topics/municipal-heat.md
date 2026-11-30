---
id: municipal-heat
title: Municipal heat
question: 'Should a city or region expand district heating or go building by building
  with heat pumps, which heat sources should the network run on — large heat pumps,
  geothermal, waste heat, CHP — how much heat storage does it need, and what does
  each path cost the power system: the question municipal heat plans, city utilities
  and district-heating operators have to answer under heat-planning laws.'
when_to_use:
- district heating versus heat pumps for a city or region
- municipal heat plan / heat zoning / heat planning law
- which heat sources for district heating (geothermal, waste heat, large heat pumps)
- heat storage and seasonal storage for a heat network
- heat pump rollout and its impact on the power grid
- decarbonising building heat
models:
- model: pypsa-eur
  methods:
  - id: district-heating-expansion
    role: the district-heat share ramp, the heat sources let into the urban central
      system, storage on or off — the keys a heat plan varies and what each does
  - id: co2-budget
    role: the emissions target that retires the gas boilers; the baseline follows
      the heating toggle, so a heat study is capped against economy-wide 1990 emissions
  - id: existing-fleet
    role: today's heating stock per cluster (build_existing_heating_distribution)
      — the boilers and heat pumps the plan starts from
  - id: pathway-myopic
    role: when the network expands and the boilers retire — horizons with carry-over
      so a 2030 heat pump is still there in 2040
  - id: geothermal-geology
    role: geothermal as a district-heat source on its geology — heat-only doublet
      cost steps and a source temperature per cluster, and enhanced geothermal CHP
      when power is part of the question
  defaults:
  - aspect: district-heating-share
    is: today's share moving towards sector.district_heating.potential (0.6) along
      the shipped progress ramp (0.25 by 2030, 1.0 by 2050) — the shipped config already
      expands district heating
    note: 'the share is a settled assumption, never a default to fall into: the study
      names the ramp (or the per-country potential) it assumes, and a hold-vs-expand
      pair is two ramps'
  - aspect: heat-sources
    is: air-source heat pumps only in the urban central system (sector.heat_pump_sources)
      — no geothermal, river or sea water unless listed
    note: 'a source question lists the sources first; geothermal''s potential (geology-based
      by default, source: geology) is built from the subsurface temperature model
      but reaches the model only through that list'
  plots:
  - id: capacity_mix
    role: district-heat supply capacity by carrier per scenario, and the decentral
      heat pump build
  - id: dispatch_weeks
    role: a winter week of the urban central heat balance — sources, storage, venting
  - id: compare_system_cost
    role: expand vs hold the network, with vs without storage, source sets
  - id: district_heating_areas
    role: where heat networks run today and how much heat they deliver, the areas
      urban central heat serves, before a run
  - id: geothermal_temperature
    role: how hot the rock is at 2, 3 and 5 km, where hydrothermal wells can feed
      the networks, before a run
  - id: energy_balance
    role: 'today''s final energy use of households and services by carrier: the gas
      and oil heating to replace'
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
---

## pypsa-eur

### Approach

pypsa-eur carries building heat per cluster in three systems — urban central (district heating), urban decentral and rural — with the district-heat share an exogenous ramp (rules/build_sector.smk:build_district_heat_share towards sector.district_heating.potential along sector.district_heating.progress) and the supply behind each system optimised: per urban central bus a heat pump per listed source (sector.heat_pump_sources; geothermal, river and sea water as limited sources with per-cluster potentials, geothermal by default as heat-only doublets priced on the subsurface temperature model in cost steps per cluster), resistive heaters, gas and biomass CHP, boilers, solar thermal, waste heat from electrolysis, fuel synthesis and the biofuel plants (BtL and electrobiofuels by default, BioSNG and the bio- and biogas methanol routes when on, each at the node of its biomass or biogas bus, sector.use_biofuel_waste_heat, use_biosng_waste_heat, use_biomethanol_waste_heat), and water tank or pit storage (sector.ttes, sector.district_heating.ptes.enable); per decentral bus heat pumps, boilers and tanks, seeded with today's heating stock. The district-heating-expansion method settles those keys and is where the two study shapes live: the share question is a scenario pair of progress dicts (expand vs hold), the source question is the supply mix the solver picks once the sources are let in (geothermal is a no-op unless listed), and storage value is ttes/ptes on vs off. The geothermal-geology method lets geothermal in on its geology (heat-only doublets per cluster, and optionally enhanced geothermal CHP). The emissions target comes from co2-budget, today's boilers and heat pumps from existing-fleet, the timing from pathway-myopic. The carrier cards district-heating, district-heating-demand-share, air-source-heat-pumps, ground-source-heat-pumps, geothermal-conventional, waste-heat-recovery, thermal-storage and building-retrofit carry the levers. Results are read off the urban central buses (supply by carrier, storage, the share of total heat) and the decentral heat pump build.

### Trade-offs

- a node is a cluster of regions, never a city: the finer the clustering the closer a cluster gets to the city in question, at the usual cost in solve time; the honest framing is the cluster that contains the city, stated as such
- heat is hourly and seasonal, so temporal resolution is the dial a heat study protects (3-hourly at most, a full year) — coarser runs flatten the winter peak that sizes the network and the storage
- the district-heat share is an assumption the model prices, not a result it finds — the robust study runs the share as a scenario dimension and compares system cost, rather than reading one share as the answer

### Limitations

- no network layout, no street-level zoning: the answer is the share of a cluster's heat on district heating and the supply mix behind it, never which streets get a pipe
- supply temperatures and losses are country-level approximations; building retrofit is exogenous unless sector.retrofitting.retro_endogen is turned on, which is costly and reads horizon-free data
- river and sea water heat sources pull extra per-year downloads (JRC HERA; Copernicus Marine needs credentials) — they stay off unless the user brings the data
- geothermal heat potentials are technical: doublets are assumed hydrothermal down to 3 km everywhere (no sediment or permeability map), sited in the Fraunhofer district-heating areas where those exist and on urban land elsewhere (GB, NO, CH, the Balkans, CY, MT, not capped by demand), with no thermal drawdown and no existing geothermal heat plants seeded
- no individual building, no hydraulic or temperature feasibility of a network; waste heat is the model's own (electrolysis, synthesis, fuel cells), not a named industrial site's
