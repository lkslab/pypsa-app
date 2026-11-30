---
id: ammonia-ships
title: Ammonia-fuelled ships
summary: 'Ammonia as a zero-carbon marine fuel — NH3-burning vessels, bunkering demand
  at ports, and the green-ammonia supply chain behind them.

  '
when_to_use:
- ammonia ships / NH3 shipping fuel
- ammonia bunkering
- green ammonia for maritime transport
- zero-carbon shipping fuel alternatives
- 'pypsa-eur carrier names: NH3, Haber-Bosch, ammonia cracker, ammonia store (no ammonia
  shipping carrier exists)'
- decarbonise shipping with ammonia
- alternative marine fuels
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:add_ammonia;
      scripts/prepare_sector_network.py:define_spatial; scripts/prepare_sector_network.py:NH3
      (l) storage tank incl. liquefaction; config/config.default.yaml:shipping_oil_share
  levers:
  - key: sector.ammonia
    effect: Enables the NH3 supply chain (Haber-Bosch, cracker, store); 'regional'
      instead of true gives nodal NH3 buses — the right basis for port-resolved bunkering.
    default: 'true'
    provenance: config/config.default.yaml:ammonia; scripts/prepare_sector_network.py:add_ammonia
  - key: sector.shipping_oil_share
    effect: 'Room-making: an added ammonia share must be deducted here (or from the
      methanol share); shares summing != 1 only warn and scale demand.'
    default: '{2020: 1, 2025: 1, 2030: 0.85, 2035: 0.65, 2040: 0.45, 2045: 0.2, 2050:
      0}'
    provenance: config/config.default.yaml:shipping_oil_share; scripts/prepare_sector_network.py:add_shipping
  - key: sector.shipping
    effect: Gate for all shipping demand.
    default: 'true'
    provenance: config/config.default.yaml:shipping; scripts/prepare_sector_network.py:add_shipping
  boundary:
  - variant: 'crude proxy: count ammonia ships under the hydrogen share'
    rung: L1
    note: sector.shipping_hydrogen_share routes the energy through nodal H2 buses
      (fuel-cell efficiency conversion) — same upstream electrolysis burden as NH3,
      but skips Haber-Bosch energy/cost and the NH3 store
  - variant: ammonia as an exogenous shipping fuel share
    rung: L2
    note: 'localised edit in add_shipping: add a shipping_ammonia_share read via get(),
      convert p_set with an NH3-engine efficiency assumption (mirror the methanol
      block''s oil-efficiency ratio), and n.add a Load on spatial.ammonia.nodes —
      supply, storage and industrial competition then work automatically; new config
      key threaded through options'
  - variant: port-resolved NH3 bunkering
    rung: L1
    note: 'on top of the L2 edit: sector.ammonia: ''regional'' gives nodal NH3 buses;
      weight the load with the shipping_demand port fractions like the H2 share does'
  - variant: grounded NH3 marine engine efficiency/cost
    rung: L3
    note: no NH3-propulsion row exists in the referenced cost data (only 'fuel cell'
      efficiency is used for the H2 share today); needs a technology-data row or explicit
      assumption
  - variant: NH3 bunkering terminals / loading infrastructure as investable assets
    rung: L4
    note: 'beyond the nodal ammonia store: new components + port data + rule/config
      plumbing'
  - variant: endogenous fuel competition (NH3 vs H2 vs methanol vs oil)
    rung: L2
    note: sector.shipping_endogenous (method [[shipping-fuel-endogenous]]) already
      lets the listed fuels among oil, methanol, LNG and H2 compete on one oil-equivalent
      '<node> shipping' bus; ammonia joins with one more entry in the supply and fuel_demand
      dicts of add_shipping (bus0 spatial.ammonia.nodes, mirror methanol), 'ammonia'
      added to the allowed shipping_endogenous values in scripts/lib/validation/config/sector.py,
      plus an NH3-engine efficiency assumption (L3)
  where:
  - change: where the ammonia shipping share/load would be added
    anchor: scripts/prepare_sector_network.py::add_shipping (one more entry in its
      share, supply, fuel_demand and demand dicts, bus0 -> spatial.ammonia.nodes);
      the same entry serves the endogenous mode
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:shipping_methanol_share;
      scripts/prepare_sector_network.py:shipping_endogenous
  - change: NH3 supply chain (synthesis, cracking, storage)
    anchor: scripts/prepare_sector_network.py::add_ammonia (sector.ammonia)
    provenance: scripts/prepare_sector_network.py:add_ammonia
  - change: EU-vs-nodal NH3 resolution
    anchor: scripts/prepare_sector_network.py::define_spatial (options['ammonia']
      == 'regional' branch)
    provenance: scripts/prepare_sector_network.py:define_spatial
  - change: port weighting for the demand placement
    anchor: rule build_shipping_demand -> shipping_demand.csv
    provenance: rules/build_sector.smk:build_shipping_demand; scripts/build_shipping_demand.py:european_ports
  data_dependencies:
  - input: cost rows 'Haber-Bosch', 'Ammonia cracker', 'NH3 (l) storage tank incl.
      liquefaction'
    required_for: the existing NH3 supply chain
    availability: exists by default via retrieve_costs (referenced in add_ammonia)
  - input: NH3 marine engine efficiency/cost row
    required_for: a grounded ammonia shipping demand conversion
    availability: absent — assumption or new costs row needed
  - input: attributed ports outflow data
    required_for: port-resolved bunkering placement
    availability: retrieved by the workflow (rule retrieve_attributed_ports)
  - input: nodal H2 buses + electrolysis (upstream of Haber-Bosch)
    required_for: green ammonia production
    availability: exists by default in sector runs
---

## pypsa-eur

### Approach

Demand side NOT covered: at this ref the shipping fuel split in add_shipping knows four shares — shipping_hydrogen_share, shipping_methanol_share, shipping_oil_share, shipping_lng_share; there is no shipping_ammonia_share key and no ammonia shipping Load/carrier, and sector.shipping_endogenous only accepts hydrogen, methanol, oil and lng, so ammonia cannot compete there either. The SUPPLY side, however, exists in full: with sector.ammonia (default true) add_ammonia builds an "NH3" carrier with Haber-Bosch synthesis Links (electricity + H2 in, per-node), ammonia crackers (NH3 back to H2) and an extendable cyclic "ammonia store" priced from the "NH3 (l) storage tank incl. liquefaction" cost row. By default all NH3 sits on a single "EU NH3" bus; sector.ammonia: "regional" resolves it to nodal NH3 buses (define_spatial). Out of the box the only NH3 consumer is industrial ammonia demand in add_industry — a full green-ammonia chain with storage, waiting for a shipping (or export) off-taker.

### Mechanism

n/a for the shipping demand. Supply: rule compose_network -> add_ammonia (gated by sector.ammonia); industrial offtake in add_industry; nodal-vs-EU spatial choice in define_spatial (options["ammonia"] == "regional").

### Not covered

Ammonia shipping demand share, NH3-engine efficiency/cost data, port bunkering infrastructure, NH3 import terminals for fuel use, and any endogenous fuel competition involving ammonia (the endogenous shipping menu covers oil, methanol, LNG and hydrogen only). Also no NH3 pipeline/transport between nodes even in regional mode (only the EU-vs-nodal bus choice).
