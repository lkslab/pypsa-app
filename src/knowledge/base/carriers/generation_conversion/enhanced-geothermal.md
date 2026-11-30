---
id: enhanced-geothermal
title: Enhanced / deep geothermal (EGS)
summary: 'Enhanced geothermal systems — engineered deep reservoirs that unlock geothermal
  power (and district heat) outside natural hydrothermal sites, with drilling-dominated
  costs and optional reservoir flexibility.

  '
when_to_use:
- add enhanced geothermal
- model EGS
- deep geothermal / hot dry rock
- engineered geothermal reservoirs
- flexible geothermal / geothermal storage flexibility
- next-generation geothermal
- geothermal anywhere, not just volcanic sites
- geothermal supply curve by geology
- EGS potential per region / cost of enhanced geothermal per country
- subsurface temperature map / geothermal resource by depth
- 'pypsa-eur carrier names: geothermal heat, geothermal organic rankine cycle, geothermal
  district heat, geothermal industry heat'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_geothermal_columns.py:select_columns; scripts/build_egs_potentials.py:column_costs;
      scripts/build_egs_potentials.py:get_capacity_factors; scripts/lib/geothermal.py:egs_costs;
      scripts/lib/geothermal.py:bin_supply_curve; scripts/prepare_sector_network.py:add_enhanced_geothermal;
      scripts/solve_network.py:add_flexible_egs_constraint; scripts/add_brownfield.py:adjust_geothermal_capacity_limits;
      rules/build_sector.smk:build_geothermal_columns; rules/build_sector.smk:build_egs_potentials;
      rules/retrieve.smk:retrieve_limberger_temperature
  levers:
  - key: sector.enhanced_geothermal.enable
    effect: 'Master switch: builds the column and EGS potential inputs and adds the
      whole chain in sector runs.'
    default: 'false'
    provenance: config/config.default.yaml:enhanced_geothermal; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.enhanced_geothermal.var_cf
    effect: true sets the well-Link efficiency to the ambient-temperature capacity
      factor (more output in cold hours); false uses 1.0.
    default: 'true'
    provenance: config/config.default.yaml:var_cf; scripts/build_egs_potentials.py:get_capacity_factors
  - key: sector.enhanced_geothermal.flexible
    effect: true adds the per-region reservoir StorageUnit and the reservoir-power
      <= well-capacity constraint; false builds must-run-shaped wells only and skips
      the constraint.
    default: 'true'
    provenance: config/config.default.yaml:flexible; scripts/solve_network.py:add_flexible_egs_constraint
  - key: sector.enhanced_geothermal.max_hours
    effect: Energy capacity of the reservoir in hours of its power.
    default: '240'
    provenance: config/config.default.yaml:max_hours; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.enhanced_geothermal.max_boost
    effect: 'Reservoir discharge p_min_pu = -max_boost: output can exceed the steady
      well output by this fraction.'
    default: '0.25'
    provenance: config/config.default.yaml:max_boost; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.enhanced_geothermal.min_temperature
    effect: Rock temperature (°C) a depth must reach to be feasible; lowering it opens
      shallower, cheaper-to-drill but less efficient sites.
    default: '150'
    provenance: config/config.default.yaml:min_temperature; scripts/build_egs_potentials.py:column_costs
  - key: sector.enhanced_geothermal.max_temperature
    effect: Cap (°C) on the production temperature fed to the cost model's plant fits
      (binary fits extrapolated above 200 °C).
    default: '250'
    provenance: config/config.default.yaml:max_temperature; scripts/lib/geothermal.py:egs_costs
  - key: sector.enhanced_geothermal.parasitic_fraction
    effect: Share of gross output used for wellfield pumping, netted out of capacity
      and spread onto the per-kW costs.
    default: '0.15'
    provenance: config/config.default.yaml:parasitic_fraction; scripts/build_egs_potentials.py:column_costs
  - key: sector.enhanced_geothermal.availability
    effect: 'Plant availability: the well Links'' p_max_pu and the full-load share
      in the levelised cost that ranks depths and steps.'
    default: '0.85'
    provenance: config/config.default.yaml:availability; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.enhanced_geothermal.lifetime
    effect: Lifetime (a) of wells, cycle and district-heat link, for the annuities
      and the depth ranking.
    default: '30'
    provenance: config/config.default.yaml:lifetime; scripts/build_egs_potentials.py:column_costs
  - key: sector.enhanced_geothermal.usd2021_to_eur
    effect: Converts the cost model's USD2021 to the model's EUR2020; the one scalar
      to move all EGS costs together.
    default: '0.836'
    provenance: config/config.default.yaml:usd2021_to_eur; scripts/build_egs_potentials.py:column_costs
  - key: sector.enhanced_geothermal.lcoe_bins
    effect: 'Upper edges (EUR/MWh_el) of the supply-curve steps per region; columns
      above the last edge are dropped, so the last edge is also a potential cut-off.
      One edge (the default) is one step per region at the region''s average cost:
      the model does not resolve where within a region the heat users and the hot
      rock coincide, so the average is what a region''s industry and district heat
      can count on; several edges let the model take the cheapest tranche first.'
    default: '[400]'
    provenance: config/config.default.yaml:lcoe_bins; scripts/lib/geothermal.py:bin_supply_curve
  - key: sector.enhanced_geothermal.reinjection_temperature
    effect: Brine reinjection temperature (°C) of the cost model; with producers_per_injector
      (1.5), flow_derating (0.77) and lateral_length (2286 m) the Ricks & Jenkins
      central deep-EGS case.
    default: '70'
    provenance: config/config.default.yaml:reinjection_temperature; scripts/lib/geothermal.py:egs_costs
  - key: sector.enhanced_geothermal.industry_heat.enable
    effect: 'Adds, per region with EGS potential (needs sector.enhanced_geothermal.enable),
      one ''<bus> geothermal industry heat <band>'' Link (carrier ''geothermal industry
      heat'') per band in industry_heat.bands from the ''<bus> geothermal heat surface''
      bus into that industrial heat bus; priced like the CHP link: the region''s p_nom_max-weighted
      ORC plant cost times the ORC efficiency times industry_heat.surcharge, so the
      delivery averages the region''s supply-curve steps while the wells keep their
      per-step cost.'
    default: 'false'
    provenance: config/config.default.yaml:industry_heat; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.enhanced_geothermal.industry_heat.bands
    effect: 'Which industrial heat loads the surface heat may serve: ''low-temperature''
      is the bus carrying the node''s ''low-temperature heat for industry'' load (''services
      urban decentral heat'' where the node has no district heating; where it is ''urban
      central heat'' the link is skipped because the ''geothermal district heat''
      CHP link already serves it), ''heat100-200'' the endogenous band bus ''<bus>
      heat100-200 industry'' (exists only with sector.industry_heat.enable: true,
      method industry-heat-endogenous). The 150 °C wellhead floor (min_temperature)
      covers both bands; hotter bands are refused by the schema.'
    default: '[low-temperature, heat100-200]'
    provenance: config/config.default.yaml:bands; scripts/lib/validation/config/sector.py:_EnhancedGeothermalIndustryHeatConfig;
      scripts/prepare_sector_network.py:_industry_heat_bus
  - key: sector.enhanced_geothermal.industry_heat.efficiency
    effect: 'Heat delivered per unit of surface heat (the Link''s efficiency); null
      takes the costs row ''geothermal: district heat-input'' (0.8), the CHP link''s
      value.'
    default: null (0.8 from the costs row)
    provenance: config/config.default.yaml:efficiency; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: sector.enhanced_geothermal.industry_heat.surcharge
    effect: 'Investment of the heat delivery as a percentage of the ORC plant investment
      (per kW_th, i.e. times the ORC efficiency); null takes the costs row ''geothermal:
      district heat surcharge'' (25 %), the CHP link''s value. A number is a percentage,
      so 25 reproduces the default and 50 doubles the delivery cost.'
    default: null (25 from the costs row)
    provenance: config/config.default.yaml:surcharge; scripts/prepare_sector_network.py:add_enhanced_geothermal
  - key: adjustments.sector.factor.Link.geothermal heat.capital_cost
    effect: 'Drilling-cost sensitivity: multiplies the capital_cost of every EGS well
      Link ''<bus> enhanced geothermal'' (carrier ''geothermal heat''; the wellfield,
      one Link per region at its average cost by default, ''<bus> enhanced geothermal
      <i>'' per step with several lcoe_bins edges, every one by the same factor) in
      compose_network after the chain is built. The carrier is ''geothermal heat'',
      not ''enhanced geothermal'' (that is only the Link name). A dict keyed by planning
      horizon applies per horizon.'
    default: 1.0 (no entry; the shipped adjustments.sector carries only the 'electricity
      distribution grid' factor)
    provenance: config/config.default.yaml:adjustments; scripts/prepare_network.py:maybe_adjust_costs_and_potentials;
      scripts/compose_network.py:maybe_adjust_costs_and_potentials
  - key: adjustments.sector.factor.Link.geothermal organic rankine cycle.capital_cost
    effect: 'Plant-cost sensitivity on the power side: multiplies the capital_cost
      of the one ''<bus> geothermal organic rankine cycle'' Link per region. Leaves
      the CHP and industry heat delivery Links alone, since their cost is derived
      before the factor applies.'
    default: 1.0 (no entry)
    provenance: config/config.default.yaml:adjustments; scripts/prepare_network.py:maybe_adjust_costs_and_potentials
  - key: adjustments.sector.factor.Link.geothermal district heat.capital_cost
    effect: Multiplies the capital_cost of the '<bus> geothermal heat district heat'
      CHP delivery Links (carrier 'geothermal district heat').
    default: 1.0 (no entry)
    provenance: config/config.default.yaml:adjustments; scripts/prepare_network.py:maybe_adjust_costs_and_potentials
  - key: adjustments.sector.factor.Link.geothermal industry heat.capital_cost
    effect: Multiplies the capital_cost of the '<bus> geothermal industry heat <band>'
      delivery Links (carrier 'geothermal industry heat', both bands at once; industry_heat.surcharge
      is the base-config route to the same number).
    default: 1.0 (no entry)
    provenance: config/config.default.yaml:adjustments; scripts/prepare_network.py:maybe_adjust_costs_and_potentials
  boundary:
  - variant: enable EGS in a sector run
    rung: L0
    note: 'sector.enhanced_geothermal.enable: true; var_cf and flexible work at their
      defaults (method geothermal-geology)'
  - variant: EGS without reservoir flexibility (must-run wells)
    rung: L0
    note: 'sector.enhanced_geothermal.flexible: false — no reservoir StorageUnits
      and no reservoir constraint'
  - variant: size the flexibility (hours / boost)
    rung: L0
    note: sector.enhanced_geothermal.max_hours / max_boost
  - variant: cheaper or dearer EGS (optimism / pessimism case)
    rung: L0
    note: usd2021_to_eur scales every EGS cost; parasitic_fraction, availability,
      min_temperature and the cost-model keys move individual terms; the adjustments.sector.factor.Link.<carrier>.capital_cost
      levers scale one part of the chain (carriers 'geothermal heat' for drilling,
      'geothermal organic rankine cycle' for the plant, 'geothermal district heat'
      and 'geothermal industry heat' for the heat delivery)
  - variant: geothermal heat into the industrial heat loads
    rung: L0
    note: 'sector.enhanced_geothermal.industry_heat.enable: true beside enable: true
      — a ''geothermal industry heat'' Link per region into the low-temperature industry
      heat bus and, with sector.industry_heat.enable (method industry-heat-endogenous),
      the 100-200 °C band bus; bands narrows it, efficiency and surcharge reprice
      it; hotter bands are not offered (150 °C wellhead floor)'
  - variant: cut the potential (e.g. a national ceiling or only sites below a cost)
    rung: L0
    note: lower the single lcoe_bins edge to cut expensive columns out of the regional
      average; a hard national ceiling on the well Links needs a custom constraint
      (L2)
  - variant: EGS as combined heat and power vs electricity-only
    rung: L0
    note: automatic — the district heat link appears wherever the region has an 'urban
      central heat' bus; no separate switch
  - variant: cost reductions over planning horizons (learning)
    rung: L2
    note: the cost model has no year dimension; a per-horizon factor needs code in
      build_egs_potentials or per-scenario adjustments
  - variant: different subsurface temperature data
    rung: L3
    note: replace the Limberger temperature model with a netCDF of the same shape
      (temperature over depth_m in 250 m steps on x/y columns) via a data.limberger_temperature
      version row; the md5 in retrieve_limberger_temperature must change with it (L2)
  - variant: hydrothermal / flash power plants above 250 °C
    rung: L3
    note: new plant fits and a feasibility branch in column_costs; the shipped cost
      model is binary EGS only
  - variant: geological constraint on potentials (sediments, permeability, faults)
    rung: L4
    note: no such map is wired; it would be a new dataset and a column attribute in
      build_geothermal_columns plus a filter in column_costs
  - variant: EGS in the electricity-only workflow
    rung: L4
    note: the chain is sector-only; would need the EGS rules wired into the electricity
      plumbing plus an attach step in add_electricity
  where:
  - change: the EGS component chain (well steps, ORC, district heat, reservoir)
    anchor: scripts/prepare_sector_network.py::add_enhanced_geothermal (main block,
      gated by sector.enhanced_geothermal.enable)
    provenance: scripts/prepare_sector_network.py:add_enhanced_geothermal
  - change: cost model, depth choice and capacity per column
    anchor: scripts/build_egs_potentials.py::column_costs; scripts/lib/geothermal.py::egs_costs
    provenance: scripts/build_egs_potentials.py:column_costs; scripts/lib/geothermal.py:egs_costs
  - change: supply-curve steps per region
    anchor: scripts/lib/geothermal.py::bin_supply_curve
    provenance: scripts/lib/geothermal.py:bin_supply_curve
  - change: temperature columns, land share and depth grid
    anchor: scripts/build_geothermal_columns.py::select_columns (rule build_geothermal_columns,
      depths_egs param)
    provenance: scripts/build_geothermal_columns.py:select_columns; rules/build_sector.smk:build_geothermal_columns
  - change: capacity factors from ambient temperature
    anchor: scripts/build_egs_potentials.py::get_capacity_factors
    provenance: scripts/build_egs_potentials.py:get_capacity_factors
  - change: reservoir solver constraint
    anchor: scripts/solve_network.py::add_flexible_egs_constraint (extra_functionality,
      enable and flexible)
    provenance: scripts/solve_network.py:add_flexible_egs_constraint; scripts/solve_network.py:extra_functionality
  - change: myopic potential bookkeeping
    anchor: scripts/add_brownfield.py::adjust_geothermal_capacity_limits
    provenance: scripts/add_brownfield.py:adjust_geothermal_capacity_limits
  - change: config schema of the EGS keys
    anchor: scripts/lib/validation/config/sector.py::_EnhancedGeothermalConfig
    provenance: scripts/lib/validation/config/sector.py:_EnhancedGeothermalConfig
  - change: industrial heat delivery (which bus a band's load sits on, the industry
      heat link)
    anchor: scripts/prepare_sector_network.py::_industry_heat_bus (called from add_enhanced_geothermal);
      schema scripts/lib/validation/config/sector.py::_EnhancedGeothermalIndustryHeatConfig
    provenance: scripts/prepare_sector_network.py:_industry_heat_bus; scripts/lib/validation/config/sector.py:_EnhancedGeothermalIndustryHeatConfig
  asserts:
  - name: egs-wells-present
    variant: enable EGS in a sector run
    check: n.links.carrier.eq('geothermal heat').any()
    stage: prepared
    note: 'no EGS well Links (carrier ''geothermal heat''): sector.enhanced_geothermal.enable
      did not land, or no region has potential below the last lcoe_bins edge'
  data_dependencies:
  - input: Limberger et al. 3-D subsurface temperature model (temperature_voxel.nc)
    required_for: every EGS run (and the default heat-only geothermal source)
    availability: retrieved by rule retrieve_limberger_temperature from Zenodo 22149195
      (CC-BY-4.0), md5-checked; Europe only
  - input: availability_matrix_onwind.nc
    required_for: the land share each column may use
    availability: built by default; requires onwind in electricity.renewable_carriers,
      otherwise build_geothermal_columns gets no availability input
  - input: temp_air_total.nc (clustered air temperature)
    required_for: the regional ambient temperature in the plant model and the var_cf
      capacity factors
    availability: built by default in sector runs
  - input: cost row 'geothermal' ('district heat surcharge', 'district heat-input')
    required_for: the CHP district heat link and, with industry_heat, the industry
      heat link (its efficiency and surcharge default to the same two values); the
      'organic rankine cycle' row is no longer read
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: urban central heat buses (district heating footprint)
    required_for: the geothermal district heat (CHP) links
    availability: exists by default in sector runs wherever the district heat share
      is nonzero
---

## pypsa-eur

### Approach

A geology-dependent EGS chain for SECTOR runs, still disabled by default (sector.enhanced_geothermal.enable: false); since the fork commit 6b3a9fd6 it runs end to end with the default var_cf: true. SUBSURFACE: rule build_geothermal_columns maps the Limberger et al. 2014 3-D subsurface temperature model of Europe (Geothermal Energy Science 2:55; 2026 release Zenodo 22149195, CC-BY-4.0; measured temperatures where they exist, crustal conduction elsewhere) onto the onshore regions on its native 10 km EPSG:3857 columns (about 3-6 km on the ground), each column carrying its temperature at 1.0-6.5 km, its ground area and the share of its weather cell available for onshore wind (availability_matrix_onwind). COSTS: rule build_egs_potentials applies the Ricks & Jenkins 2025 EGS cost model (Joule, "Pathways to national-scale adoption of enhanced geothermal power"; supplementary code Zenodo 15485307, CC-BY-4.0; GETEM-derived binary/ORC plant fits, quadratic well costs, stimulation, exploration, interest during construction, NREL ATB 2023 O&M), ported vectorised to scripts/lib/geothermal.py:egs_costs and reproducing the source's reference table, to every column at 2.5, 3.5, 4.5, 5.5 and 6.5 km: a depth is feasible where the rock reaches min_temperature 150 °C (the binary-cycle floor), the production temperature fed to the plant fits is capped at max_temperature 250 °C, wellfield pumping (parasitic_fraction 0.15) is netted out so capacity and costs are per net kW_el, and USD2021 converts to EUR2020 at usd2021_to_eur 0.836. Each column keeps its cheapest depth by levelised cost (availability 0.85, lifetime 30 a, the costs' discount rate); its capacity is the cost model's technical density times the column's area times its onwind land share. Columns are grouped per region into LCOE steps (lcoe_bins, EUR/MWh_el; the default is the single edge 400, so each region is one step holding its whole potential at the capacity-weighted mean cost, efficiency and depth of its columns, anything above 400 dropped; several edges such as 75, 100, 125, 150, 175, 200, 250, 300, 400 restore a stepped curve). Output egs_potentials.csv, one row per region and step: p_nom_max (MW_el net), well_capex and plant_capex (EUR/kW_el), fom (EUR/kW_el/yr), efficiency (net electricity per heat extracted), lcoe, depth and temperature; plus egs_capacity_factors.csv, the Ricks et al. binary-plant response to the deviation of the regional air temperature from its mean (var_cf). NETWORK (add_enhanced_geothermal): a free extendable "geothermal heat" Generator on one "EU enhanced geothermal systems" bus feeds, per region, well Links "<bus> enhanced geothermal" (one per region by default; "<bus> enhanced geothermal <i>", one per step, with several edges) into a "<bus> geothermal heat surface" bus, sized in heat: p_nom_max = MW_el / efficiency, p_max_pu = availability, capital cost = (annuity + FOM share) x well capex x efficiency, efficiency = the hourly capacity factor under var_cf. One "<bus> geothermal organic rankine cycle" Link per region converts surface heat to electricity at the capacity-weighted step efficiency (about 0.13 in NL) with the cost model's plant capex; wherever an "<bus> urban central heat" bus exists a "<bus> geothermal heat district heat" Link (carrier "geothermal district heat") delivers the surface heat at efficiency 0.8 (the technology-data "geothermal" row's "district heat-input") for 25 % of the plant cost (its "district heat surcharge"), i.e. CHP. With industry_heat.enable (off by default) a "<bus> geothermal industry heat <band>" Link (carrier "geothermal industry heat") delivers the surface heat the same way into the industrial heat loads of industry_heat.bands: the node's "low-temperature heat for industry" bus (skipped where that is the "urban central heat" bus the CHP link already serves) and the endogenous "<bus> heat100-200 industry" bus (present only with sector.industry_heat.enable). With flexible: true (default) each surface bus gets a "<bus> geothermal reservoir" StorageUnit (max_hours 240, p_min_pu = -max_boost 0.25, cyclic), and solve_network's add_flexible_egs_constraint caps each region's reservoir power by that region's well capacity. Myopic runs subtract earlier builds from the well potentials (add_brownfield.py:adjust_geothermal_capacity_limits). Real-data check on a 50-region Europe: cheapest steps DE 114, HU 98, HR 99, IT 75, FR 116 EUR2020/MWh_el; FI, SE, mainland NO, EE, AL and ME have no potential below 400. The totals are very large (TW scale in FR and ES): treat the capacity as unbounded and the costs per region as the information.

### Mechanism

rule retrieve_limberger_temperature (dataset limberger_temperature in data/versions.csv, md5-checked) -> rule build_geothermal_columns (scripts/build_geothermal_columns.py: select_columns, column_area, sample_cells) -> rule build_egs_potentials (scripts/build_egs_potentials.py: column_costs over scripts/lib/geothermal.py egs_costs, then bin_supply_curve; get_capacity_factors from temp_air_total.nc) -> egs_potentials.csv, egs_capacity_factors.csv, compose_network inputs only when enable is true -> scripts/prepare_sector_network.py:add_enhanced_geothermal from the main block. solve_network.py's extra_functionality calls add_flexible_egs_constraint only when enable AND flexible are true.

### Not covered

No EGS in the electricity-only workflow (the chain lives in prepare_sector_network). No hydrothermal power new-build and no flash plants: every site is a stimulated binary/ORC EGS plant, and rock above 250 °C is priced with the 250 °C plant fit. No learning: the cost model is one central 2021-vintage case for every planning horizon. No thermal drawdown of the reservoir over the plant life. No sediment or permeability map: capacity follows temperature and land only, so the potentials are technical, not geological reserves, and very large. The 2.5-6.5 km depth grid is fixed in build_geothermal_columns (depths_egs), not a config key. The heat source behind all wells is one free EU node, so the regional differentiation lives in the well steps, not in the source. Heat-only geothermal for district heating is a separate chain (the geothermal-conventional card, source: geology).
