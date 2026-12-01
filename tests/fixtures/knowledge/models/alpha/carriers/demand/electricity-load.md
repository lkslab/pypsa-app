---
levers:
- key: load.scaling_factor
  effect: Scales the whole load.
  default: "1.0"
boundary:
- variant: scale the load
  rung: L1
demand_dimensions:
  sectors: [electricity]
---

## Approach

Hourly national load disaggregated to nodes.

## Mechanism

The load is read per country and spread over the nodes by population and GDP.

## Not covered

Sector coupling demand such as heat and transport.
