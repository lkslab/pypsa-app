---
id: locational-electricity-markets
title: Locational electricity markets
question: 'Should electricity be priced by node, by zone, or nationally — and what
  does the current zone map cost? The live EU bidding-zone-review / GB zonal-pricing
  question: how a reconfiguration would change prices, congestion rent, redispatch
  bills, siting and investment signals, and who wins or loses.

  '
when_to_use:
- nodal vs zonal vs national pricing comparison
- bidding-zone split / reconfiguration study
- what does redispatch / congestion management cost under the current zones
- flow-based market coupling / FBMC vs NTC study
- locational price spreads, congestion rent, investment-signal distortion
- would zone X face higher prices under nodal pricing
- market-zone split / reconfiguration study
- how much redispatch does the current single zone cause
- flow-based vs NTC cross-zonal capacity comparison
- locational price spreads and congestion rent
- investment-signal distortion from zonal averaging
analysis: null
quantities:
- id: electricity-price
user_inputs: []
deliverables:
- id: marginal_prices
  kind: figure
  title: Mean price by bus carrier
  shows: 'the level: load-weighted mean price per bus carrier, one bar per network'
  quantities:
  - electricity-price
  preset: marginal_prices
- id: price_duration
  kind: figure
  title: Price duration curve
  shows: 'the statistics: each bus carrier''s price sorted descending over the share
    of snapshots'
  quantities:
  - electricity-price
  preset: price_duration
---
