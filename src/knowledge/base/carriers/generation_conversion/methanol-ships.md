---
id: methanol-ships
title: Methanol-fuelled ships
summary: 'Methanol as a marine fuel — methanol-burning vessels, their bunkering demand,
  and the e-methanol / biomethanol supply chain feeding them.

  '
when_to_use:
- methanol ships / methanol shipping fuel
- e-methanol for maritime transport
- green shipping fuel share
- shipping decarbonisation pathway
- methanol bunkering demand
- 'pypsa-eur carrier names: shipping methanol, methanol, methanolisation'
- methanol ships / e-methanol shipping
- green methanol marine fuel
- methanol bunkering
- MeOH-powered vessels
- alternative marine fuels
- 'known in pypsa-eur as: shipping methanol'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:add_methanol;
      scripts/prepare_sector_network.py:methanolisation; scripts/prepare_sector_network.py:add_biomass_to_methanol;
      scripts/build_shipping_demand.py:total international navigation; config/config.default.yaml:shipping_methanol_share;
      scripts/prepare_sector_network.py:shipping_endogenous
  levers:
  - key: sector.shipping_methanol_share
    effect: Per-horizon methanol fraction of navigation energy — THE lever; interpolated
      linearly between dict keys.
    default: '{2020: 0, 2025: 0, 2030: 0.15, 2035: 0.35, 2040: 0.55, 2045: 0.8, 2050:
      1}'
    provenance: config/config.default.yaml:shipping_methanol_share; scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping_oil_share
    effect: Complementary fossil share (falls to 0 by 2050); rebalance when changing
      the methanol share.
    default: '{2020: 1, 2025: 1, 2030: 0.85, 2035: 0.65, 2040: 0.45, 2045: 0.2, 2050:
      0}'
    provenance: config/config.default.yaml:shipping_oil_share; scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping_methanol_efficiency
    effect: Methanol engine efficiency; the demand conversion uses shipping_oil_efficiency
      / shipping_methanol_efficiency, so raising it cuts methanol demand.
    default: '0.4'
    provenance: config/config.default.yaml:shipping_methanol_efficiency; scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping_oil_efficiency
    effect: Reference oil-engine efficiency the navigation energy statistics are assumed
      to embody; enters the methanol (and H2) conversion ratio.
    default: '0.4'
    provenance: config/config.default.yaml:shipping_oil_efficiency; scripts/prepare_sector_network.py:add_shipping
  - key: sector.methanol.regional_methanol_demand
    effect: true resolves the shipping methanol demand buses per node (port-weighted
      placement matters); default pools demand at one EU bus.
    default: 'false'
    provenance: config/config.default.yaml:regional_methanol_demand; scripts/prepare_sector_network.py:define_spatial
  - key: sector.methanol.biomass_to_methanol
    effect: Enables the biomass-to-methanol supply route competing with methanolisation.
    default: 'true'
    provenance: config/config.default.yaml:biomass_to_methanol; scripts/prepare_sector_network.py:add_methanol
  - key: sector.min_part_load_methanolisation
    effect: p_min_pu of the methanolisation Link — restricts how flexibly e-methanol
      production can follow cheap electricity.
    default: '0.3'
    provenance: config/config.default.yaml:min_part_load_methanolisation; scripts/prepare_sector_network.py:add_industry
  - key: sector.shipping
    effect: Gate for all shipping demand.
    default: 'true'
    provenance: config/config.default.yaml:shipping; scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping_endogenous
    effect: List of fuels with an optimised share; including methanol makes it compete
      with the other listed fuels (oil, lng, hydrogen) on one oil-equivalent shipping
      bus per node for the demand the other fuels' shares leave uncovered. The listed
      fuels' own share dicts are ignored.
    default: '[]'
    provenance: config/config.default.yaml:shipping_endogenous; scripts/prepare_sector_network.py:shipping_endogenous
  boundary:
  - variant: methanol shipping ramp to 100% by 2050
    rung: L0
    note: the default share schedule — nothing to change
  - variant: faster/slower methanol uptake, or partial (methanol+oil) end state
    rung: L1
    note: edit shipping_methanol_share / shipping_oil_share per horizon; sums != 1
      warn and scale demand
  - variant: port-resolved methanol bunkering demand
    rung: L1
    note: 'sector.methanol.regional_methanol_demand: true (production remains an EU
      pool — nodal production/transport is L4)'
  - variant: different engine efficiency assumptions
    rung: L1
    note: shipping_methanol_efficiency / shipping_oil_efficiency
  - variant: force GREEN methanol only (exclude biomass route)
    rung: L1
    note: 'sector.methanol.biomass_to_methanol: false and every other route switch
      off — biomass_to_methanol_cc, e_biomethanol, biogas_to_methanol, e_biogas_methanol,
      grey_methanol, blue_methanol (all false by default) — leaves methanolisation
      (H2+CO2) as the supply route; existing grey plants under existing_capacities.industry_plants
      (myopic/perfect) and import methanol (sector.imports) still feed the pool when
      present'
  - variant: methanol-vessel capital cost in the objective
    rung: L2
    note: no vessel cost anywhere; attach capital/marginal cost to the shipping methanol
      Link in add_shipping (cost data on you, L3)
  - variant: seasonal/voyage-resolved shipping profile
    rung: L3
    note: p_set is a flat annual average; a time series needs external shipping-activity
      data replacing the constant in add_shipping
  - variant: endogenous fuel competition across shipping fuels
    rung: L0
    note: 'sector.shipping_endogenous: [methanol, oil, lng] (add hydrogen to let H2
      compete; method [[shipping-fuel-endogenous]]); no vessel costs, ammonia not
      an allowed fuel (see ammonia-ships)'
  where:
  - change: shipping methanol bus/Load/Link creation and the efficiency conversion
    anchor: scripts/prepare_sector_network.py::add_shipping (methanol entries of its
      supply and demand dicts, both modes)
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:shipping_endogenous
  - change: methanol carrier, store and supply technologies
    anchor: scripts/prepare_sector_network.py::add_methanol / ::add_carrier_buses;
      methanolisation in ::add_industry
    provenance: scripts/prepare_sector_network.py:add_methanol; scripts/prepare_sector_network.py:add_carrier_buses;
      scripts/prepare_sector_network.py:add_industry
  - change: demand regionalisation (EU vs nodal shipping methanol buses)
    anchor: scripts/prepare_sector_network.py::define_spatial (regional_methanol_demand
      branch)
    provenance: scripts/prepare_sector_network.py:define_spatial
  - change: port weighting of international navigation
    anchor: rule build_shipping_demand -> scripts/build_shipping_demand.py
    provenance: rules/build_sector.smk:build_shipping_demand; scripts/build_shipping_demand.py:european_ports
  data_dependencies:
  - input: cost row 'methanolisation' (hydrogen/electricity/carbondioxide-input) +
      'General liquid hydrocarbon storage (product)' for the methanol store
    required_for: e-methanol production and storage costs; the shipping link's CO2
      release factor
    availability: exists by default via retrieve_costs (referenced in add_industry/add_carrier_buses)
  - input: co2 stored buses (captured CO2 supply for methanolisation)
    required_for: e-methanol carbon input
    availability: exists by default (add_co2_tracking chain)
  - input: attributed ports outflow data + energy_totals navigation columns
    required_for: demand magnitude and placement
    availability: retrieved/built by the workflow (rules retrieve_attributed_ports
      / build_shipping_demand / build_energy_totals)
  - input: biomass potentials (solid biomass supply)
    required_for: the biomass-to-methanol and e-biomethanol routes
    availability: must be built (rule build_biomass_potentials); exists by default
      in sector runs
---

## pypsa-eur

### Approach

Fully covered and the DEFAULT deep-decarbonisation shipping fuel: sector.shipping_methanol_share ramps from 0 (2025) via 0.15 (2030) to 1.0 (2050) — mirrored by shipping_oil_share falling to 0, while shipping_hydrogen_share stays 0 in every year. In add_shipping the methanol fraction of total navigation (domestic population-weighted + international port-weighted, see build_shipping_demand) becomes a "shipping methanol" Load, converted with the efficiency ratio shipping_oil_efficiency/shipping_methanol_efficiency (0.4/0.4, methanol engines assumed as efficient as oil engines, Fourth IMO GHG Study, so the fuel energy equals the oil-equivalent demand). A free extendable "conversion" Link feeds it from the methanol bus ("EU methanol" by default) and releases combustion CO2 to "co2 atmosphere" at the methanol carbon content (efficiency2 = "methanolisation" carbondioxide-input) — carbon-neutral overall when the methanol was made from captured CO2, since methanolisation books the same amount as negative. Supply: the methanol carrier bus + store come from add_methanol/add_carrier_buses; production is "methanolisation" (H2 + electricity + CO2 from co2 stored, built in add_industry with p_min_pu = min_part_load_methanolisation 0.3) and "biomass-to-methanol" (add_biomass_to_methanol, sector.methanol.biomass_to_methanol default true); off by default and added in add_methanol: e-biomethanol, biogas to methanol, e-biogas-methanol, and fossil grey and blue methanol from the gas bus (sector.methanol.e_biomethanol / biogas_to_methanol / e_biogas_methanol / grey_methanol / blue_methanol, see [[e-methanol]]). All of them feed the same pool, so the ship burns whatever mix the pool holds. Demand placement can be regionalised with sector.methanol.regional_methanol_demand (nodal "shipping methanol" buses instead of one EU bus). With methanol listed in sector.shipping_endogenous (empty by default; method shipping-fuel-endogenous) its share is replaced by an endogenous choice: an extendable flat-output "<node> shipping methanol" link from the methanol bus onto the node's oil-equivalent "shipping" bus (efficiency shipping_methanol_efficiency / shipping_oil_efficiency, same CO2 booking) competes with the other listed fuels for the demand the remaining exogenous shares leave uncovered.

### Mechanism

rule build_shipping_demand -> port-weighted international navigation; rule compose_network: add_methanol creates the methanol carrier/bus/store (add_carrier_buses), add_industry adds the methanolisation Link, add_shipping (gated by sector.shipping) reads shipping_methanol_share via get() (linear interpolation between horizon keys) and builds bus/Load/Link. Shares not summing to 1 without endogenous fuels only warn and scale demand.

### Not covered

By default fuel choice is exogenous — shares are hand-set per horizon; with sector.shipping_endogenous methanol competes with the other listed fuels (oil, LNG, H2) on fuel cost and CO2, but never with ammonia (not an allowed fuel). The load is a flat annual average (no seasonality, no voyage structure). No bunkering infrastructure, port storage or methanol transport between nodes (single EU methanol bus by default; even with regional_methanol_demand only the DEMAND buses are nodal — production still feeds one EU pool). No dedicated methanol-vessel cost row (the efficiency ratio is the whole vessel representation); no ammonia alternative exists at all (see ammonia-ships). Domestic and international navigation get the same fuel mix.
