---
id: shipping-demand
title: Shipping demand (maritime navigation fuels)
summary: 'Energy demand of domestic and international navigation (shipping), its allocation
  to port regions, and its split across marine fuels (oil / hydrogen / methanol) over
  time.

  '
when_to_use:
- add or change shipping / maritime / navigation demand
- green shipping fuels / hydrogen ships / ammonia or methanol shipping
- marine fuel oil / bunker fuel demand
- ports in the model
- international bunkers emissions
- scale shipping demand
- H2 liquefaction for shipping
- 'known in pypsa-eur as: shipping, shipping oil, shipping methanol, shipping LNG,
  shipping hydrogen'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/build_shipping_demand.py:properties_outflows;scripts/prepare_sector_network.py:add_shipping;rules/build_sector.smk:rule
      build_shipping_demand;scripts/prepare_sector_network.py:shipping_endogenous;scripts/prepare_sector_network.py:lng_co2_intensity
  levers:
  - key: sector.shipping
    effect: Toggles add_shipping on/off.
    default: 'true'
    provenance: config/config.default.yaml:shipping;scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping_hydrogen_share
    effect: H2 share per investment year (dict 2020-2050), always liquefied.
    default: 0 for all years
    provenance: config/config.default.yaml:shipping_hydrogen_share;scripts/prepare_sector_network.py:shipping_hydrogen_share
  - key: sector.shipping_methanol_share
    effect: Methanol share per investment year.
    default: '2020: 0 ... 2050: 1'
    provenance: config/config.default.yaml:shipping_methanol_share;scripts/prepare_sector_network.py:shipping_methanol_share
  - key: sector.shipping_oil_share
    effect: Fuel-oil share per investment year; sum != 1 scales total shipping demand.
    default: '2020: 1 ... 2050: 0'
    provenance: config/config.default.yaml:shipping_oil_share;scripts/prepare_sector_network.py:shipping_oil_share
  - key: sector.shipping_oil_efficiency
    effect: Fuel-oil propulsion efficiency; reference for converting demand to H2/methanol
      quantities.
    default: '0.4'
    provenance: config/config.default.yaml:shipping_oil_efficiency;scripts/prepare_sector_network.py:shipping_oil_efficiency
  - key: sector.shipping_methanol_efficiency
    effect: Methanol propulsion efficiency (demand multiplier oil_eff/methanol_eff).
    default: '0.4'
    provenance: config/config.default.yaml:shipping_methanol_efficiency;scripts/prepare_sector_network.py:shipping_methanol_efficiency
  - key: sector.shipping_endogenous
    effect: List of fuels (hydrogen, methanol, oil, lng) whose share is optimised.
      Their own *_share is ignored and they compete for the demand the other fuels'
      shares leave uncovered, via extendable flat-output links onto one oil-equivalent
      '<node> shipping' bus. E.g. [methanol, oil, lng] with default shares leaves
      hydrogen (share 0) as the only exogenous fuel and optimises the full demand.
    default: '[] (all fuels exogenous)'
    provenance: config/config.default.yaml:shipping_endogenous;scripts/prepare_sector_network.py:shipping_endogenous
  - key: sector.shipping_lng_share
    effect: LNG share per investment year, served through CH4 liquefaction.
    default: 0 for all years
    provenance: config/config.default.yaml:shipping_lng_share;scripts/prepare_sector_network.py:shipping_lng_share
  - key: sector.shipping_lng_efficiency / shipping_lng_methane_slip / shipping_methane_gwp100
    effect: LNG engine efficiency (placeholder), methane slip share (FuelEU Maritime
      Annex II, LNG Otto dual-fuel) and the GWP100 the slip is booked at as CO2-equivalent
      (IPCC AR4).
    default: 0.4 / 0.031 / 25.0
    provenance: config/config.default.yaml:shipping_lng_efficiency;config/config.default.yaml:shipping_lng_methane_slip;config/config.default.yaml:shipping_methane_gwp100;scripts/prepare_sector_network.py:lng_co2_intensity
  - key: sector.regional_oil_demand
    effect: Regional vs single EU bus for the shipping-oil load.
    default: 'true'
    provenance: config/config.default.yaml:regional_oil_demand;scripts/prepare_sector_network.py:regional_oil_demand
  - key: sector.methanol.regional_methanol_demand
    effect: Regional vs single EU bus for the shipping-methanol load.
    default: 'false'
    provenance: config/config.default.yaml:regional_methanol_demand;scripts/prepare_sector_network.py:regional_methanol_demand
  - key: energy.energy_totals_year
    effect: Statistics year of the navigation totals baseline.
    default: '2023'
    provenance: config/config.default.yaml:energy_totals_year;rules/build_sector.smk:energy_totals_year
  boundary:
  - variant: change the marine fuel mix per year
    rung: L0
    note: Edit the per-year dicts of the four shares (hydrogen, methanol, oil, LNG;
      must sum to 1 unless intentional scaling).
  - variant: let the model choose the marine fuel mix (oil, methanol, LNG, hydrogen)
    rung: L0
    note: List the competing fuels in sector.shipping_endogenous (method [[shipping-fuel-endogenous]]);
      the list is the same for every horizon, but the per-year shares of the other
      fuels set how much demand is left to optimise; LNG goes through CH4 liquefaction
      and its methane slip counts as CO2-equivalent
  - variant: scale total shipping demand
    rung: L1
    note: 'Deliberately let the four shares sum to !=1 with shipping_endogenous empty
      (the code warns but proceeds: ''increased or decreased demand assumptions'').'
  - variant: ammonia shipping
    rung: L5
    note: No shipping ammonia share/carrier in the config or add_shipping, and not
      an allowed shipping_endogenous fuel either; new logic needed (a new entry in
      the supply dict of add_shipping is the template).
  - variant: different port allocation (own port/cargo data)
    rung: L3
    note: Replace the attributed_ports dataset input (datasets.attributed_ports /
      rule retrieve_attributed_ports) with same-schema geojson including properties_outflows.
  - variant: seasonal shipping profile
    rung: L2
    note: Static p_set in add_shipping; replace with a time series.
  where:
  - change: fuel split, efficiencies, liquefaction, emissions
    anchor: scripts/prepare_sector_network.py:add_shipping
    provenance: scripts/prepare_sector_network.py:add_shipping
  - change: endogenous fuel competition and LNG/H2 liquefaction
    anchor: scripts/prepare_sector_network.py:add_shipping (endogenous and supply
      dicts)
    provenance: scripts/prepare_sector_network.py:shipping_endogenous;scripts/prepare_sector_network.py:lng_co2_intensity
  - change: international-navigation port allocation
    anchor: rule build_shipping_demand -> scripts/build_shipping_demand.py
    provenance: rules/build_sector.smk:rule build_shipping_demand;scripts/build_shipping_demand.py:sjoin_nearest
  - change: ports dataset
    anchor: rule retrieve_attributed_ports / datasets.attributed_ports
    provenance: rules/retrieve.smk:rule retrieve_attributed_ports;config/config.default.yaml:attributed_ports
  data_dependencies:
  - input: attributed ports json with cargo outflows (attributed_ports dataset)
    required_for: international navigation allocation
    availability: exists by default (retrieved archive; global ports, filtered to
      Europe scope)
  - input: JRC-IDEES + eurostat navigation energy totals
    required_for: demand level
    availability: must be built (Europe only)
  - input: pop_weighted_energy_totals.csv
    required_for: domestic navigation allocation
    availability: must be built
  - input: methanol and H2 infrastructure buses
    required_for: non-oil fuel shares
    availability: exists by default in sector networks
  demand_dimensions:
    driver: Country domestic + international navigation final energy (JRC-IDEES/eurostat)
    spatial: 'International: port cargo-outflow fractions (attributed ports, nearest
      region); domestic: population weighting'
    temporal: Annual-constant static p_set
    scenario: Four per-year fuel-share dicts (2020-2050) via get(); shares summing
      !=1 scale demand; fuels listed in sector.shipping_endogenous share the residual
      through an optimised mix; baseline via energy.energy_totals_year
---

## pypsa-eur

### Approach

Nodal navigation demand split by default per investment year into 'shipping hydrogen', 'shipping methanol', 'shipping oil' and 'shipping LNG' loads (the hydrogen and LNG shares are zero by default), each with its own efficiency conversion relative to fuel oil, CO2 booked on the supply links; international demand allocated by real port cargo volumes, domestic by population. Fuels listed in sector.shipping_endogenous (empty by default; method shipping-fuel-endogenous) are an optimisation choice instead: they compete for the demand the exogenous shares of the other fuels leave uncovered, through one '<node> shipping demand' load in oil-equivalent MWh on a '<node> shipping' bus.

### Mechanism

rule build_shipping_demand (scripts/build_shipping_demand.py) distributes each country's 'total international navigation' across regions by the outflow volumes of ports from the attributed-ports dataset (sjoin_nearest of ports to regions, properties_outflows fractions). add_shipping in scripts/prepare_sector_network.py adds population-weighted 'total domestic navigation', forms p_set = total * 1e6 / nhours, and applies get(shipping_{hydrogen,methanol,oil,lng}_share, investment_year), with share 0 for every fuel in shipping_endogenous. Per MWh of oil-equivalent demand a fuel needs shipping_oil_efficiency / its own efficiency: methanol shipping_methanol_efficiency, LNG shipping_lng_efficiency (which includes the slipped fuel), hydrogen the fuel-cell efficiency, times the 'H2 liquefaction' hydrogen input. Exogenous fuels get a load in fuel units on a '<node> shipping <fuel>' bus (methanol and oil on one EU bus unless methanol.regional_methanol_demand / regional_oil_demand) fed by a ' conversion' link. Hydrogen always pays H2 liquefaction (capital cost and electricity input on the link); LNG links run from the gas bus and pay CH4 liquefaction (technology-data electricity input and capital cost), with CO2 booked as CO2-equivalent, the burnt share at the gas CO2 intensity plus the slipped methane (shipping_lng_methane_slip, FuelEU Maritime) at shipping_methane_gwp100. Methanol's CO2 is the methanolisation carbondioxide-input. Exogenous shares summing to != 1 without endogenous fuels are allowed and act as demand scaling (logged warning); with endogenous fuels the residual 1 - sum is optimised, and none is left if the exogenous shares reach 1. Endogenous links are extendable with p_min_pu 1 (flat output over the year) and efficiency 1 / fuel demand.

### Not covered

No ammonia shipping in either mode; flat profile (no seasonality); port allocation applies only to international navigation (domestic is population-weighted); no explicit efficiency-improvement pathway for ships beyond the static efficiency ratios. Endogenous links carry no ship or engine capital cost and no fleet turnover, so the optimised mix is bounded only by fuel costs, liquefaction costs and the economy-wide CO2 limit, and the cheapest fuel tends to take the whole residual.
