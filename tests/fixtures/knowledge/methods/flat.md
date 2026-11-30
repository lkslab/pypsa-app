---
id: flat
title: Compare optimal capacity across scenarios
family: comparison
when_to_use:
- more than one solved network and a question about what changed between them
models:
- model: pypsa-eur
  version_anchor: {ref: "308c7397", date: "2026-09-01"}
  success_metric:
  - name: capacity-differs
    check: "True"
- model: pypsa-earth
---

## pypsa-eur

### What

Reads optimal capacity per carrier from two solved networks and reports the difference.

### Notes

Needs both networks solved with the same carriers.

## pypsa-earth

### What

Reads optimal capacity per carrier from two solved networks and reports the difference.

### Notes

Needs both networks solved with the same carriers.
