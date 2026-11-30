---
id: district-heating-expansion
title: district-heating-expansion — the district-heat share, its sources and storage
  per cluster
family: sector-coupling
when_to_use:
- district heating versus heat pumps for a city or region
- municipal heat plan / heat zoning
- which heat sources should district heating use (geothermal, waste heat, large heat
  pumps)
- heat storage need for a district heating system
- how far should the district heating network expand
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  execution:
  - kind: config
    key: sector.district_heating.potential
    value: 0.6
    note: 'the maximum share of a country''s heat demand district heating can reach
      (the shipped default; a {country: share} dict is accepted). Read by build_district_heat_share,
      a {horizon} rule, so it may vary per scenario.'
  - kind: config
    key: sector.district_heating.progress
    value:
      2030: 0.25
      2040: 0.55
      2050: 1.0
    note: how much of the gap between today's share and the potential is closed by
      each horizon (the shipped values at those years; 2050 reaches the potential).
      A conservative-vs-ambitious expansion pair is two of these dicts; read per horizon.
  - kind: config
    key: sector.heat_pump_sources
    value:
      urban central:
      - air
      - geothermal
      urban decentral:
      - air
      rural:
      - air
      - ground
    note: 'the shipped list plus geothermal for the urban central system: that one
      word is what lets the geothermal potential (the geology cost steps, see [[geothermal-geology]])
      into the model. river_water and sea_water are legal entries but pull extra per-year
      downloads (JRC HERA; Copernicus Marine needs credentials), so leave them out
      unless the user brings the data.'
  - kind: config
    key: sector.district_heating.direct_utilisation_heat_sources
    value:
    - geothermal
    note: 'the shipped default: geothermal heat enters the network directly where
      its temperature allows, with a heat pump only for the rest. Keep in step with
      heat_pump_sources.'
  - kind: config
    key: sector.ttes
    value: true
    note: the shipped default; central water tank storage per urban central bus, decentral
      tanks elsewhere. Pits are the separate sector.district_heating.ptes.enable (default
      true). Both false is the no-storage counterfactual for a storage-value question.
  - kind: config
    key: sector.heat_vent.urban central
    value: true
    note: 'the shipped default: a venting Generator at a small marginal cost so a
      district heating bus never goes infeasible on oversupply. Leave on; the vented
      energy is a diagnostic, not a result.'
  - kind: invocation
    note: 'no target changes. Read the district heat system off the urban central
      buses: n.links with bus1 on an "urban central heat" bus give the supply mix
      (p_nom_opt and dispatched energy per carrier), n.stores on the same buses the
      storage, and the share itself is the ratio of the urban central heat load to
      total heat load in n.loads_t.p_set.'
  invalidates:
  - build_district_heat_share
  - build_geothermal_columns
  - build_geothermal_heat_potential
  - build_cop_profiles
  - build_direct_heat_source_utilisation_profiles
  - compose_network
  - solve_network
  budget:
    jobs: 7
    class: hours
  success_metric:
  - name: district-heat-system-present
    needs: prepared
    check: (n.loads.carrier == 'urban central heat').any() and n.links.carrier.str.startswith('urban
      central').any()
    expect: an urban central heat load and at least one urban central supply technology
      per cluster
  - name: geothermal-reaches-the-model
    needs: prepared
    check: n.links.carrier.str.contains('geothermal').any() or n.generators.carrier.str.contains('geothermal').any()
    expect: a geothermal heat component exists once geothermal is listed under heat_pump_sources.urban
      central
  - name: supply-mix-solved
    needs: solved
    check: n.links.loc[n.links.bus1.isin(n.buses.index[n.buses.carrier == 'urban central
      heat']), 'p_nom_opt'].sum() > 0
    expect: the solver built district-heat supply capacity behind the assumed share
---

## pypsa-eur

### What

pypsa-eur splits every cluster's heat demand into urban central (district heating), urban decentral and rural systems. The district-heat share is an exogenous ramp: rules/build_sector.smk:build_district_heat_share takes today's share from the energy balances and moves it towards sector.district_heating.potential (0.6 by default, or a per-country dict) along sector.district_heating.progress, a {year: fraction} dict of how much of the gap is closed by each horizon, so the share a study assumes is a settled input, never an optimisation result. What the model does optimise is the supply mix behind that share: scripts/prepare_sector_network.py:add_heat adds, per urban central bus, one heat pump per source listed in sector.heat_pump_sources (air by default; geothermal, river_water and sea_water are the limited sources whose potential rules/build_sector.smk:build_cop_profiles and build_geothermal_heat_potential turn into a per-cluster cap), resistive heaters, gas and biomass CHP, boilers, solar thermal, waste heat from electrolysis, fuel synthesis, fuel cells and the biofuel plants (add_waste_heat; the biofuel groups at the node of the feed bus), and water tank storage when sector.ttes is on and pit storage when sector.district_heating.ptes.enable is on. Geothermal is the catch: its potential — by default heat-only doublets priced on the Limberger subsurface temperature model in cost steps per cluster with a per-cluster source temperature (source: geology, since the fork commit 6b3a9fd6; the Fraunhofer ISI potential at a constant 65 °C is source: manz) — only reaches the model if geothermal is listed under heat_pump_sources.urban central, and it is used directly (no heat pump) only when it is also in direct_utilisation_heat_sources. The share keys are read by a {horizon} build rule and the supply keys in compose_network, so all of them may vary per scenario (a high-vs-low district heating pair is two progress dicts).

### Notes

A node is a cluster of regions, never a city: the district heating a study sees is the clustered share of all the towns in that cluster, so the answer to a municipal question is the share and the supply mix at the cluster's scale, stated as such. Supply temperatures and losses are country-level approximations (sector.district_heating.supply_temperature_approximation, district_heating_loss), building retrofit is exogenous unless sector.retrofitting.retro_endogen is turned on (costly, S-tier data), and sector.enhanced_geothermal stays off here: enhanced geothermal CHP and the geothermal heat source's caveats (technical potentials, a depth-only hydrothermal assumption, urban-land siting outside the Fraunhofer district-heating countries) live in [[geothermal-geology]]. Pair with [[co2-budget]] for the target, [[existing-fleet]] for today's heating stock (build_existing_heating_distribution seeds the decentral boilers and heat pumps), [[pathway-myopic]] when the question is when the network expands. The carrier cards district-heating, district-heating-demand-share, air-source-heat-pumps, ground-source-heat-pumps, geothermal-conventional, waste-heat-recovery and thermal-storage carry the levers.
