---
id: hydrogen-export-demand
title: Hydrogen export demand
summary: 'Hydrogen produced inside the modelled region and shipped/piped out as an
  export — represented as an extra demand (exogenous load or price-driven endogenous
  sink) at export ports.

  '
when_to_use:
- add hydrogen exports
- green hydrogen export scenario
- export H2 to Europe / world market
- hydrogen shipping from ports
- sell hydrogen abroad at a market price
- power-to-X export hub
- how much H2 can my country export
- ammonia or fuel export demand
- RE matching rules for exported hydrogen (additionality)
- export volume sweep / sensitivity
- 'known in pypsa-eur as: H2 liquefaction'
models:
- model: pypsa-eur
  version_anchor:
    ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723
    date: '2026-11-24'
  out_of_box:
    provenance: scripts/prepare_sector_network.py:add_shipping; scripts/prepare_sector_network.py:shipping
      hydrogen; scripts/prepare_sector_network.py:add_import_options; config/config.default.yaml:imports
  levers: []
  boundary:
  - variant: fixed H2 export demand at selected (e.g. port) nodes
    rung: L3
    note: add a Load on the chosen '<node> H2' buses with an annual-volume-derived
      p_set, following the add_shipping 'shipping hydrogen' pattern; needs a small
      data input for volumes/locations plus a script edit — no native config
  - variant: price-driven endogenous export sink
    rung: L3
    note: add a negative-sign Generator (or Load with negative marginal utility via
      a Store/Link construction) on an export bus, priced at an assumed world-market
      price — mirror of add_import_options' fixed prices
  - variant: export volume as a sweep dimension (like earth's {h2export})
    rung: L4
    note: needs new rule + wildcard plumbing in rules/build_sector.smk and prepare_sector_network
      inputs — no existing wildcard carries export volume
  - variant: intra-European H2 trade
    rung: L0
    note: already endogenous via the H2 pipeline network between countries — not an
      'export demand', just transmission
  - variant: Europe importing (not exporting) green H2/fuels
    rung: L0
    note: sector.imports.enable with per-carrier prices (add_import_options) — the
      built-in mirror of this card
  where:
  - change: template for an exogenous H2 Load at chosen buses
    anchor: scripts/prepare_sector_network.py:add_shipping
    provenance: scripts/prepare_sector_network.py:add_shipping
  - change: template for a price-based cross-border fuel interface
    anchor: scripts/prepare_sector_network.py:add_import_options
    provenance: scripts/prepare_sector_network.py:add_import_options; config/config.default.yaml:imports
  - change: rule plumbing for a new export step
    anchor: rules/compose.smk (compose_network rule inputs/params, which feed prepare_sector_network.py)
    provenance: rules/compose.smk:compose_network
  data_dependencies:
  - input: export volumes and port locations (user assumption)
    required_for: any export-demand variant
    availability: absent — must be user-supplied
  - input: world-market H2 price assumption
    required_for: price-driven export sink
    availability: absent for exports (sector.imports.price documents the import-side
      analogue)
  demand_dimensions:
    driver: not modelled; would be an exogenous policy volume or world-market price
      assumption
    spatial: not modelled; natural attachment points are nodal H2 buses at ports (cf.
      add_shipping's port-based shipping demand)
    temporal: not modelled; simplest is a flat profile — no ship-batch profile machinery
      exists
    scenario: not modelled; would need new wildcard/config plumbing (L4) to sweep
      volumes
---

## pypsa-eur

### Approach

Nothing — pypsa-eur has no hydrogen (or other fuel) export demand mechanism. Grepping rules/ and scripts/prepare_sector_network.py for export/h2export finds no export bus, export load, or export wildcard. Hydrogen demand arises only endogenously (industry, shipping, synfuels): e.g. add_shipping creates Loads with carrier "shipping hydrogen". The mirror concept exists instead: Europe as an IMPORTER of green fuels via add_import_options (sector.imports.enable, fixed import prices per carrier including H2).

### Mechanism

Absent. Nearest in-repo patterns: (a) add_shipping's "shipping hydrogen" Load on a nodal demand bus fed from the nodal H2 bus, the template for attaching an exogenous H2 demand at chosen nodes; (b) add_import_options — the reverse (import) mechanism with per-carrier prices.

### Not covered

Any representation of hydrogen leaving the modelled system as a demand: no export ports, no export volume wildcard, no export price sink.
