---
id: electric-ferries
title: Electric ferries (battery shipping)
summary: 'Battery-electric vessels — ferries and short-sea shipping charging from
  the grid at ports, electrifying part of navigation demand.

  '
when_to_use:
- electric ferries / battery ships
- electrify shipping / short-sea shipping
- shore power for vessels / port charging
- domestic navigation electrification
- 'pypsa-eur: no electric shipping carrier exists — shipping carriers are shipping
  hydrogen, shipping methanol, shipping oil, shipping LNG'
- electric ferries / e-ferries
- battery ships / electric vessels
- short-sea shipping electrification
- shore power / cold ironing demand
- electrify domestic navigation
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/build_shipping_demand.py:total
      international navigation; scripts/build_shipping_demand.py:european_ports; rules/build_sector.smk:build_shipping_demand
  levers:
  - key: sector.shipping
    effect: Gate for all shipping demand (any fuel).
    default: 'true'
    provenance: config/config.default.yaml:shipping; scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping_oil_share
    effect: Would need reducing to make room for an (added) electric share; shares
      not summing to 1 only warn — an electric carve-out can also just deduct demand
      here as a crude energy-removal proxy.
    default: '{2020: 1, 2025: 1, 2030: 0.85, 2035: 0.65, 2040: 0.45, 2045: 0.2, 2050:
      0}'
    provenance: config/config.default.yaml:shipping_oil_share; scripts/prepare_sector_network.py:add_shipping
  boundary:
  - variant: 'crude proxy: remove the ferry fraction from shipping demand (treat it
      as part of base electric load growth)'
    rung: L1
    note: let the three shipping shares sum to < 1 by the electric fraction — add_shipping
      only warns; the electricity side is then unaccounted (add it via a load scaling
      elsewhere)
  - variant: any electric shipping share at all
    rung: L2
    note: 'no key exists; smallest edit in add_shipping: add a shipping_electric_share
      read via get(), and n.add a Load on the AC nodes for that fraction of p_set
      converted with an electric-propulsion efficiency (pattern-copy the H2 share
      block, dropping the fuel-cell conversion); new config key threaded through options'
  - variant: domestic-only (ferry/short-sea) electrification
    rung: L2
    note: domestic_navigation and international_navigation are separate series inside
      add_shipping before being summed — apply the electric share to the domestic
      term only; the data split exists out of the box
  - variant: route-resolved ferry demand (which crossings, what schedule)
    rung: L3
    note: needs ferry route/traffic data mapped to ports — the attributed-ports outflow
      data regionalises international freight, not ferry crossings
  - variant: vessel batteries and port charging power as investable components
    rung: L4
    note: new Store/Link components at port nodes plus cost rows and config keys —
      no scaffold exists
  - variant: endogenous electric-vs-fuel vessel competition
    rung: L5
    note: shipping shares are exogenous; competition needs new decision variables/constraints
  where:
  - change: where an electric shipping share/load would be added
    anchor: scripts/prepare_sector_network.py::add_shipping (beside the shipping_hydrogen_share
      block)
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:shipping_hydrogen_share
  - change: port-weighted regionalisation of navigation demand
    anchor: scripts/build_shipping_demand.py (rule build_shipping_demand, attributed
      ports sjoin)
    provenance: scripts/build_shipping_demand.py:european_ports; rules/build_sector.smk:build_shipping_demand
  data_dependencies:
  - input: attributed_ports.json (port locations + outflow volumes)
    required_for: nodal placement of (international) shipping demand incl. any electric
      carve-out
    availability: retrieved by the workflow (rule retrieve_attributed_ports)
  - input: energy_totals 'total domestic navigation' column
    required_for: the domestic (ferry-heavy) demand term
    availability: exists by default (rule build_energy_totals)
  - input: electric-vessel efficiency/cost assumptions and ferry route data
    required_for: grounded electric-ferry modelling beyond a share
    availability: absent from the repo
---

## pypsa-eur

### Approach

Not covered. Shipping demand is split exogenously between exactly three fuels — shipping_hydrogen_share, shipping_methanol_share, shipping_oil_share (add_shipping) — with no electricity option and no battery-vessel representation. The demand side is well developed though: domestic navigation comes population-weighted from energy totals ("total domestic navigation"), while international navigation is regionalised by PORT activity — rule build_shipping_demand assigns each country's "total international navigation" energy to nodes by the outflow volumes of ports (attributed_ports.json via rule retrieve_attributed_ports, nearest-region join). Both are summed into one all_navigation series BEFORE the fuel shares apply, so ferries (mostly domestic) cannot even be targeted by tweaking the existing shares. Grid electricity reaches ports only implicitly through the regular AC buses.

### Mechanism

n/a for electric vessels. Adjacent machinery: rule build_shipping_demand -> shipping_demand.csv (port weighting); rule compose_network -> add_shipping builds per-fuel Loads (flat annual-average p_set, no seasonal profile) from all_navigation = domestic + international.

### Not covered

Any electric-shipping share, vessel batteries, charging power limits at ports, shore power, route/crossing resolution, or domestic-vs-international fuel differentiation (one fuel mix for both).
