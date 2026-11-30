---
id: coal-power-plants
title: Coal and lignite power plants
summary: 'Hard-coal- and lignite-fired power stations as dispatchable thermal generators
  — the existing fleet, optional expansion, coal with carbon capture, and phase-out
  mechanics.

  '
when_to_use:
- add coal power plants
- lignite / hard coal generation
- coal phase-out / retire coal by year
- coal in the power mix
- existing coal fleet
- coal with carbon capture / coal CC
- ramping or unit commitment for coal plants
- coal fuel price or efficiency
- 'pypsa-eur carrier names: coal, lignite, coal CC'
- coal phase-out
- retire coal plants / coal retirement year
- lignite / brown coal / hard coal
- model existing coal fleet
- add a coal power station
- coal capacity expansion / new coal build
- carbon price on coal generation
- emissions cap forcing coal offline
- coal plant emissions / CO2 from coal
- 'known in pypsa-eur as: Coal, coal, Coal marginal, Lignite, lignite, Lignite marginal'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/add_electricity.py:attach_conventional_generators; scripts/add_electricity.py:load_and_aggregate_powerplants;
      scripts/prepare_sector_network.py:add_generation; scripts/add_electricity.py:SECTOR_CARRIERS;
      scripts/prepare_perfect_foresight.py:apply_phase_outs; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  levers:
  - key: electricity.conventional_carriers
    effect: Include/exclude the existing coal and lignite fleet (remove 'coal'/'lignite'
      to drop it).
    default: '[nuclear, oil, OCGT, CCGT, coal, lignite, geothermal, waste, biomass]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.extendable_carriers.Generator
    effect: Add 'coal'/'lignite' to allow expansion (default has neither); candidates
      only at buses with existing plants unless everywhere_powerplants is set.
    default: '[solar, solar-hsat, onwind, offwind-ac, offwind-dc, offwind-float, OCGT,
      CCGT]'
    provenance: config/config.default.yaml:extendable_carriers; scripts/add_electricity.py:attach_conventional_generators
  - key: electricity.powerplants_filter
    effect: Pandas query on DateIn/DateOut — the config-level coal phase-out knob
      for the static fleet (e.g. exclude units with DateOut before the modelled year).
    default: (DateOut > 2025 or DateOut != DateOut) and (DateIn < 2026 or DateIn !=
      DateIn)
    provenance: config/config.default.yaml:powerplants_filter; scripts/build_powerplants.py:add_custom_powerplants
  - key: conventional.unit_commitment
    effect: true attaches committable attributes to coal/lignite (and OCGT/CCGT/nuclear)
      from data/unit_commitment.csv; linearized UC in the solver.
    default: 'false'
    provenance: config/config.default.yaml:unit_commitment; scripts/add_electricity.py:attach_conventional_generators
  - key: conventional.dynamic_fuel_price
    effect: true uses monthly World Bank coal price series for marginal cost instead
      of the static costs-row fuel price.
    default: 'false'
    provenance: config/config.default.yaml:dynamic_fuel_price; scripts/add_electricity.py:attach_conventional_generators
  - key: sector.conventional_generation
    effect: 'Add ''coal: coal'' and/or ''lignite: lignite'' to restore coal power
      in (overnight) sector runs as extendable Links at every node.'
    default: '{OCGT: gas, CCGT: gas} — no coal entry'
    provenance: config/config.default.yaml:conventional_generation; scripts/prepare_sector_network.py:add_generation
  - key: sector.coal_cc
    effect: true adds extendable 'coal CC' Links (coal to power with capture; capture
      cost/energetics from the 'biomass CHP capture' row, sector.cc_fraction analogue
      is the capture_rate cost attribute) at every node in sector runs.
    default: 'false'
    provenance: config/config.default.yaml:coal_cc; scripts/prepare_sector_network.py:add_h2_gas_infrastructure
  - key: existing_capacities.conventional_carriers
    effect: Which fuels the myopic brownfield step carries over as aged Links — lignite
      and coal are included, so existing coal appears in myopic sector runs with age-based
      retirement.
    default: '[lignite, coal, oil, uranium]'
    provenance: config/config.default.yaml:conventional_carriers; scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - key: sector.regional_coal_demand
    effect: true disaggregates industrial coal demand to nodes ('coal for industry'
      per node) instead of one EU bus; the coal fuel bus itself stays EU-level.
    default: 'false'
    provenance: config/config.default.yaml:regional_coal_demand; scripts/prepare_sector_network.py:define_spatial
  - key: solving.constraints.CCL
    effect: true enforces per-country min/max capacity per carrier from data/agg_p_nom_minmax.csv
      — usable as a national coal cap or floor.
    default: 'false'
    provenance: config/config.default.yaml:CCL; scripts/solve_network.py:add_CCL_constraints
  - key: costs.overwrites
    effect: Override coal/lignite fuel price, efficiency, VOM etc. in prepare_costs
      (deprecated config route; prefer data/custom_costs.csv via costs.custom_cost_fn).
    default: '{} (empty)'
    provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
  boundary:
  - variant: run with the existing coal/lignite fleet (electricity workflow)
    rung: L0
    note: default — coal and lignite in electricity.conventional_carriers
  - variant: full coal phase-out
    rung: L1
    note: remove 'coal'/'lignite' from electricity.conventional_carriers (elec) and
      from existing_capacities.conventional_carriers (myopic); overnight sector runs
      already exclude coal
  - variant: retire coal by a target year
    rung: L1
    note: electricity.powerplants_filter query on DateOut; in myopic foresight retirement
      is automatic from build_year+lifetime; perfect foresight applies existing_capacities.phase_outs
      (config list of carriers/countries/year — edit or extend it, L1)
  - variant: allow new coal build (electricity workflow)
    rung: L1
    note: add 'coal'/'lignite' to electricity.extendable_carriers.Generator; add fueltype
      'Coal' to electricity.everywhere_powerplants for greenfield siting at all buses
  - variant: coal power in an overnight sector run
    rung: L1
    note: 'add ''coal: coal'' (and ''lignite: lignite'') to sector.conventional_generation'
  - variant: coal with carbon capture (new build, sector run)
    rung: L0
    note: 'sector.coal_cc: true — extendable ''coal CC'' links at every node'
  - variant: unit commitment / ramping for coal
    rung: L0
    note: 'conventional.unit_commitment: true (values per carrier in data/unit_commitment.csv;
      changing them is L3)'
  - variant: cap/floor national coal capacity
    rung: L1
    note: 'solving.constraints.CCL: true + coal/lignite rows in data/agg_p_nom_minmax.csv'
  - variant: change coal fuel price / efficiency / CO2 intensity
    rung: L1
    note: costs.overwrites in config (fuel/efficiency/VOM...; CO2 intensity is not
      in the overwrite list — that needs data/custom_costs.csv, L3)
  - variant: retrofit existing coal units with capture or biomass co-firing
    rung: L5
    note: no retrofit machinery; 'coal CC' is greenfield-only — coupling it to existing
      plant capacity or adding co-firing shares needs new component logic and constraints
  - variant: regional coal supply (mines, import terminals, transport)
    rung: L5
    note: define_spatial pins coal/lignite to single EU buses; regionalising supply
      means reworking spatial.coal plus data for locations/capacities
  where:
  - change: fleet attachment, extendable candidates, UC, fuel prices
    anchor: scripts/add_electricity.py::attach_conventional_generators (called from
      rule compose_network)
    provenance: scripts/add_electricity.py:attach_conventional_generators; rules/compose.smk:compose_network
  - change: '''hard coal'' -> coal carrier mapping and fleet construction'
    anchor: scripts/add_electricity.py::load_and_aggregate_powerplants (carrier_dict);
      rule build_powerplants
    provenance: scripts/add_electricity.py:carrier_dict; rules/build_electricity.smk:build_powerplants
  - change: sector coal generation links (opt-in) and coal CC block
    anchor: scripts/prepare_sector_network.py::add_generation; ::add_h2_gas_infrastructure
      (coal CC suffix)
    provenance: scripts/prepare_sector_network.py:add_generation; scripts/prepare_sector_network.py:coal
      CC
  - change: myopic brownfield coal fleet with vintages
    anchor: scripts/add_existing_baseyear.py::add_power_capacities_installed_before_baseyear
    provenance: scripts/add_existing_baseyear.py:add_power_capacities_installed_before_baseyear
  - change: national phase-out years from config (perfect foresight only)
    anchor: scripts/prepare_perfect_foresight.py::apply_phase_outs (config existing_capacities.phase_outs)
    provenance: scripts/prepare_perfect_foresight.py:apply_phase_outs; config/config.default.yaml:phase_outs
  - change: EU-level coal/lignite fuel buses
    anchor: scripts/prepare_sector_network.py::define_spatial (spatial.coal / spatial.lignite)
      and ::add_carrier_buses
    provenance: scripts/prepare_sector_network.py:define_spatial; scripts/prepare_sector_network.py:add_carrier_buses
  data_dependencies:
  - input: powerplantmatching database (fueltypes Hard Coal, Lignite)
    required_for: existing fleet in electricity workflow and myopic brownfield
    availability: retrieved by the workflow; good European coverage
  - input: cost rows 'coal', 'lignite' (fuel, efficiency, CO2 intensity, VOM) and
      'biomass CHP capture' (for coal CC)
    required_for: all coal economics and the CC variant
    availability: exists by default via retrieve_costs + rule process_cost_data
  - input: data/unit_commitment.csv (coal, lignite columns)
    required_for: conventional.unit_commitment
    availability: exists by default
  - input: co2 stored buses / CO2 sequestration chain
    required_for: sector.coal_cc captured CO2 output
    availability: exists by default in sector runs (add_co2_tracking)
  - input: data/agg_p_nom_minmax.csv
    required_for: CCL national capacity limits
    availability: template exists by default; coal rows user-authored
---

## pypsa-eur

### Approach

Electricity workflow: "coal" and "lignite" are in electricity.conventional_carriers, so the existing fleet from powerplantmatching (rule build_powerplants; "hard coal" is mapped to the "coal" carrier by carrier_dict in load_and_aggregate_powerplants) is attached by attach_conventional_generators as Generators with p_nom_min = p_nom, marginal cost = VOM + fuel/efficiency and CO2 emissions from the coal/lignite cost rows (add_co2_emissions). Neither carrier is in electricity.extendable_carriers.Generator by default, so there is no coal expansion out of the box. Optional per-carrier unit commitment (data/unit_commitment.csv has coal and lignite columns: ramp limits 0.9/0.6, min up/down 8 h, start-up costs) via conventional.unit_commitment, and monthly dynamic coal fuel prices via conventional.dynamic_fuel_price. Myopic/perfect foresight sector runs: add_existing_baseyear rebuilds the existing coal and lignite fleet as fuel->AC Links with build_year and lifetime per grouping year (existing_capacities.conventional_carriers includes lignite, coal), so plants retire endogenously by age; under perfect foresight, compose_network additionally applies the national coal/lignite phase-out years configured in existing_capacities.phase_outs (apply_phase_outs in prepare_perfect_foresight.py; default list has DE, DK, FI, HU, SK, GR, IE, NL, RS at 2030 and further rows) — for overnight/myopic runs the list is ignored with a warning and retirement follows powerplant lifetimes. Sector option sector.coal_cc (default false) adds an extendable "coal CC" Link at every node — coal to electricity with capture (capture energetics from the "biomass CHP capture" cost row applied at coal CO2 intensity, captured CO2 to the co2 stored buses).

### Mechanism

rule build_powerplants -> rule compose_network, which calls add_electricity.py (attach_conventional_generators, costs from rule process_cost_data). Sector overnight: add_electricity skips coal/lignite generators in sector runs (both are in SECTOR_CARRIERS) and sector.conventional_generation does NOT contain coal by default, so an overnight sector run has no coal power at all; adding "coal: coal" / "lignite: lignite" there makes add_generation create extendable Links from the EU-level coal/lignite buses (define_spatial keeps coal and lignite as single "EU coal"/"EU lignite" buses; only industrial coal demand can be regionalised via sector.regional_coal_demand). Fuel supply buses/stores/generators come from add_carrier_buses.

### Not covered

No greenfield coal expansion in the default electricity workflow (add 'coal'/'lignite' to extendable_carriers.Generator, candidates then only at buses with existing plants unless electricity.everywhere_powerplants is used). Overnight sector runs drop coal entirely by default — this is deliberate (decarbonisation focus) but often surprises users comparing against the electricity workflow. The "coal CC" link is greenfield new-build only; there is no retrofit of existing coal units to capture, no biomass co-firing, no coal-to-liquids/gasification, and no coal CHP (options["chp"]["fuel"] could take "coal" — see the combined-heat-and-power carrier card for that L1 route and its cost caveat). Coal and lignite fuel supply is a single European bus each — no mines, no domestic-vs-import split, no transport costs (see fossil-fuel-supply carrier card). The perfect-foresight phase-out table is hardcoded in Python, not config.
