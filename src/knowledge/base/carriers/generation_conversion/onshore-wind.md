---
id: onshore-wind
title: Onshore wind
summary: 'Land-based wind turbine generation with weather-driven hourly output and
  land-availability-limited expansion potential.

  '
when_to_use:
- add wind power on land
- onshore wind farms / wind parks
- wind turbines
- increase / limit onshore wind potential
- change the wind turbine model
- keep wind away from cities / setback distances
- wind capacity factors look wrong
- how much wind can a country build on land
- existing onshore wind fleet
- repowering / evolving turbine technology over horizons
- 'pypsa-eur carrier names: onwind, onshore wind'
- keep wind away from cities or forests
- how much wind can this country build on land
- 'known in pypsa-eur as: onwind, onshore wind'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/determine_availability_matrix.py:distance_grid_codes;
      scripts/build_renewable_profiles.py:correction_factor; scripts/add_brownfield.py:adjust_renewable_profiles;
      scripts/add_existing_baseyear.py:add_existing_renewables
  levers:
  - key: electricity.renewable_carriers
    effect: Include/exclude 'onwind' as a modelled carrier.
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, hydro]'
    provenance: config/config.default.yaml:renewable_carriers; rules/build_electricity.smk:input_profile_tech
  - key: electricity.extendable_carriers.Generator
    effect: Whether onwind capacity is optimisable beyond the existing fleet.
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
      CCGT]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_wind_and_solar
  - key: renewable.onwind.resource.turbine
    effect: 'atlite turbine power curve; accepts a single name or a {year: turbine}
      dict for horizon-dependent technology.'
    default: Vestas_V112_3MW
    provenance: config/config.default.yaml:turbine; scripts/build_renewable_profiles.py:models
  - key: renewable.onwind.capacity_per_sqkm
    effect: MW installable per km2 of eligible land; linearly scales p_nom_max.
    default: '3'
    provenance: config/config.default.yaml:capacity_per_sqkm; scripts/build_renewable_profiles.py:capacity_per_sqkm
  - key: renewable.onwind.corine.grid_codes
    effect: CORINE classes eligible for wind siting.
    default: '[12..29, 31, 32]'
    provenance: config/config.default.yaml:grid_codes; scripts/determine_availability_matrix.py:grid_codes
  - key: renewable.onwind.corine.distance
    effect: Setback buffer [m] applied around corine.distance_grid_codes (artificial
      surface classes 1-6) — the urban setback lever.
    default: '1000.0'
    provenance: config/config.default.yaml:distance_grid_codes; scripts/determine_availability_matrix.py:distance_grid_codes
  - key: renewable.onwind.natura
    effect: true excludes the natura protected-area raster.
    default: 'true'
    provenance: config/config.default.yaml:natura; scripts/determine_availability_matrix.py:natura
  - key: renewable.onwind.luisa
    effect: Alternative 50m LUISA land-cover codes (or false).
    default: 'false'
    provenance: config/config.default.yaml:luisa; scripts/determine_availability_matrix.py:luisa
  - key: renewable.onwind.correction_factor
    effect: Scalar multiplier on the capacity-factor time series (crude wake/availability
      derating).
    default: '1.0'
    provenance: config/config.default.yaml:correction_factor; scripts/build_renewable_profiles.py:correction_factor
  - key: renewable.onwind.resource.smooth
    effect: atlite power-curve smoothing (fleet-dispersion effect on the aggregate
      curve).
    default: 'false'
    provenance: config/config.default.yaml:smooth; scripts/build_renewable_profiles.py:resource
  - key: renewable.onwind.resource_classes
    effect: Number of capacity-factor bins per region — separate generators per resource
      class.
    default: '1'
    provenance: config/config.default.yaml:resource_classes; scripts/build_renewable_profiles.py:resource_classes
  - key: renewable.onwind.clip_p_max_pu
    effect: Capacity factors below this are zeroed.
    default: '0.01'
    provenance: config/config.default.yaml:clip_p_max_pu; scripts/build_renewable_profiles.py:clip_p_max_pu
  - key: renewable.onwind.cutout
    effect: Weather cutout; 'default' resolves to atlite.default_cutout.
    default: default
    provenance: config/config.default.yaml:default_cutout; rules/common.smk:input_cutout
  - key: electricity.estimate_renewable_capacities
    effect: Existing-fleet attachment (technology_mapping Onshore -> onwind); from_powerplantmatching
      plant-level or from_irenastat country totals; expansion_limit caps p_nom_max
      relative to installed.
    default: '{enable: true, from_powerplantmatching: true, year: 2024}'
    provenance: config/config.default.yaml:technology_mapping; scripts/add_electricity.py:attach_renewable_powerplants
  - key: solving.constraints.CCL
    effect: Per-country onwind capacity min/max from data/agg_p_nom_minmax.csv (solving.agg_p_nom_limits).
    default: 'false'
    provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
  - key: adjustments.electricity
    effect: Generic factor/absolute overrides per carrier in prepare_network (e.g.
      scale onwind capital_cost or p_nom_max).
    default: 'false'
    provenance: config/config.default.yaml:adjustments; scripts/prepare_network.py:maybe_adjust_costs_and_potentials
  boundary:
  - variant: enable/disable onwind or freeze it at existing capacity
    rung: L0
    note: electricity.renewable_carriers / extendable_carriers.Generator
  - variant: stricter siting (larger setbacks, fewer land classes, lower density)
    rung: L1
    note: renewable.onwind.corine.distance / grid_codes / capacity_per_sqkm; natura
  - variant: different turbine model
    rung: L1
    note: renewable.onwind.resource.turbine — any atlite-shipped turbine name
  - variant: turbine technology improving over planning horizons (myopic)
    rung: L1
    note: 'resource.turbine: {2020: ..., 2030: ...} dict; per-year profiles consumed
      by add_brownfield::adjust_renewable_profiles (overnight runs use the earliest
      year only — attach_wind_and_solar selects ds.year.min())'
  - variant: wake or availability derating
    rung: L1
    note: renewable.onwind.correction_factor (scalar; no spatially resolved wake model)
  - variant: cap or force onshore wind per country
    rung: L1
    note: solving.constraints.CCL + rows in data/agg_p_nom_minmax.csv; EU-wide floors
      via solving.constraints.BAU
  - variant: different weather year
    rung: L1
    note: 'atlite.default_cutout: europe-1940-2024-era5 + move snapshots (archived,
      ERA5-only); an unarchived cutout needs data.cutout.source: build + CDS API (L3)'
  - variant: correct the existing fleet
    rung: L3
    note: data/custom_powerplants.csv + electricity.custom_powerplants (rule build_powerplants),
      or from_irenastat totals (L1)
  - variant: custom power curve not shipped with atlite
    rung: L3
    note: resource params are passed straight to the atlite wind method (func(**resource)
      in build_renewable_profiles) — atlite accepts a custom turbine config as data;
      supply it in atlite's expected format and reference it from resource.turbine
  - variant: two competing turbine classes (e.g. low-wind-speed turbines) as separate
      carriers
    rung: L4
    note: 'new renewable.<name> block + carrier registration is not enough: the onshore-region
      routing in rules/build_electricity.smk hardcodes (onwind, solar, solar-hsat)
      in determine_availability_matrix and build_renewable_profiles inputs — extend
      those lambdas and add a costs row (data/custom_costs.csv can add new technology
      rows); no joint land constraint exists for wind (add_solar_potential_constraints
      is solar-only) so shared-land competition needs an analogous constraint (L5)'
  - variant: explicit setbacks from individual objects (roads, buildings, radar)
    rung: L5
    note: only raster-class buffers exist; needs new exclusion data + custom logic
      in determine_availability_matrix.py
  where:
  - change: eligibility and setbacks (corine codes, buffer, natura, luisa)
    anchor: scripts/determine_availability_matrix.py (rule determine_availability_matrix)
    provenance: scripts/determine_availability_matrix.py:distance_grid_codes; rules/build_electricity.smk:determine_availability_matrix
  - change: profile computation, turbine models per year, resource classes
    anchor: scripts/build_renewable_profiles.py (rule build_renewable_profiles)
    provenance: scripts/build_renewable_profiles.py:models; rules/build_electricity.smk:build_renewable_profiles
  - change: generator attachment + existing fleet
    anchor: scripts/add_electricity.py::attach_wind_and_solar / ::attach_renewable_powerplants
    provenance: scripts/add_electricity.py:attach_wind_and_solar; scripts/add_electricity.py:attach_renewable_powerplants
  - change: country-wise capacity limits
    anchor: scripts/solve_network.py::add_CCL_constraints (solving.constraints.CCL)
    provenance: scripts/solve_network.py:add_CCL_constraints
  - change: myopic vintages + per-horizon profile switching
    anchor: scripts/add_existing_baseyear.py::add_existing_renewables; scripts/add_brownfield.py::adjust_renewable_profiles
    provenance: scripts/add_existing_baseyear.py:add_existing_renewables; scripts/add_brownfield.py:adjust_renewable_profiles
  data_dependencies:
  - input: weather cutout (default europe-2013-sarah3-era5)
    required_for: wind speed fields for profiles
    availability: retrieved from archive by default; other years via europe-1940-2024-era5
      or a built cutout (CDS API)
  - input: CORINE land-cover raster (retrieve_corine) / optional LUISA
    required_for: eligibility + setback buffers
    availability: retrieved by the workflow; Europe-only (MD/UA via determine_availability_matrix_MD_UA)
  - input: natura.tiff raster
    required_for: protected-area exclusion
    availability: retrieved by the workflow
  - input: powerplantmatching database (Technology Onshore)
    required_for: existing fleet
    availability: retrieved by the workflow (rule build_powerplants)
  - input: technology-data cost row 'onwind'
    required_for: capex/opex/lifetime
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: IRENASTAT statistics
    required_for: from_irenastat and myopic vintages
    availability: exists by default (pm.data.IRENASTAT)
---

## pypsa-eur

### Approach

Fully covered. 'onwind' is in electricity.renewable_carriers and electricity.extendable_carriers.Generator by default. Land eligibility comes from rule determine_availability_matrix: CORINE classes 12-32 (agricultural and semi-natural classes) are eligible, artificial-surface classes 1-6 are excluded WITH a 1000 m buffer (renewable.onwind.corine.distance over distance_grid_codes — the setback mechanism), natura protected areas excluded, optional LUISA alternative, excluder_resolution 100 m. rule build_renewable_profiles computes per-clustered-region hourly profiles and p_nom_max with the atlite wind method (turbine Vestas_V112_3MW, capacity_per_sqkm 3, optional smoothing of the power curve via resource.smooth and cutout-windspeed rescaling via resource.add_cutout_windspeed, correction_factor 1.0, optional capacity-factor resource classes per region). attach_wind_and_solar in scripts/add_electricity.py adds one Generator per bus(+bin) with capital_cost = costs.at['onwind', 'capital_cost']. Existing fleet: with electricity.estimate_renewable_capacities.from_powerplantmatching (default true), attach_renewable_powerplants sjoins powerplantmatching plants with Technology 'Onshore' into the class regions and forces the capacity in via p_nom / p_nom_min; IRENASTAT country totals are the from_irenastat alternative. The turbine can be given as a {year: turbine} dict: build_renewable_profiles then emits one profile per year and, in myopic runs, adjust_renewable_profiles in add_brownfield.py switches each planning horizon to the closest year's profile — the mechanism for evolving turbine technology; add_existing_renewables in add_existing_baseyear.py builds IRENA-based vintages and add_land_use_constraint subtracts existing capacity from p_nom_max.

### Mechanism

rule determine_availability_matrix (atlite ExclusionContainer: corine include-codes + buffered exclusion codes + natura [+ luisa]) -> rule build_renewable_profiles (profile_onwind.nc: profile, p_nom_max, average_distance per bus/bin; buses below code-default min_p_max_pu / min_p_nom_max thresholds dropped) -> rule compose_network (attach_wind_and_solar + existing fleet). Profiles are computed directly on clustered regions (clustering runs before add_electricity), so there is no renewable aggregation step. Costs from rule process_cost_data ('onwind' row). Country capacity limits via solving.constraints.CCL (add_CCL_constraints).

### Not covered

No wake losses or hub-height adjustment beyond the single turbine power curve and the optional scalar correction_factor; one turbine model per carrier (a second turbine class competing for the same land needs a new carrier — see boundary); no explicit infrastructure-level setbacks (roads/buildings/radar) beyond the raster class buffer; no repowering logic coupling new builds to existing sites (myopic vintages simply retire on lifetime); no turbine noise/visual constraints. min_p_max_pu / min_p_nom_max are read in build_renewable_profiles.py but absent from config.default.yaml (dormant code-default hooks).
