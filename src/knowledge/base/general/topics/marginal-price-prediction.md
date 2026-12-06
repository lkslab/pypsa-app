---
id: marginal-price-prediction
title: Marginal price prediction
question: 'What will marginal electricity (or hydrogen, or heat) prices look like
  in this system — their temporal shape over the day and the year, their spatial distribution
  across nodes or zones, and their statistics: mean, duration curve, zero-price share,
  spike frequency, hours at the ceiling? The modelling substrate is ordinary capacity
  expansion; what changes is that the price series itself is the deliverable, not
  a by-product.

  '
when_to_use:
- what will electricity prices be in 2030 / 2040 in this scenario
- price duration curve for my scenario
- when and where are prices high, zero or negative
- capture price / market value my asset would earn
- how often does the price spike, and to what level
- hydrogen or heat price in the model
analysis: null
quantities:
- id: electricity-price
- id: energy-balance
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
- id: price_heatmap
  kind: figure
  title: Daily price heatmap
  shows: 'the temporal shape: daily price per bus carrier, the chronology the duration
    curve destroys'
  quantities:
  - electricity-price
  preset: price_heatmap
- id: dispatch_weeks
  kind: figure
  title: Hourly balance
  shows: why the price is what it is — the hourly balance behind the priced hours
  quantities:
  - energy-balance
  preset: dispatch_weeks
---
