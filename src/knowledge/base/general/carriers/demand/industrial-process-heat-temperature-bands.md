---
id: industrial-process-heat-temperature-bands
title: Industrial process heat by temperature band
summary: 'Splitting industrial process-heat demand into temperature levels (low-grade
  <100C, 100-200C steam, 200-500C, >500C furnace heat) so that each band can be supplied
  — and decarbonised — by the technologies physically able to reach it.

  '
when_to_use:
- industrial process heat by temperature
- high-temperature industrial heat
- industrial steam demand
- heat pumps for industry
- electrify industrial heat / electric boilers for factories
- hydrogen for high-temperature furnaces
- which fuels can supply kiln or furnace heat
- temperature bands / temperature levels of industry heat
- decarbonise process heat
- industrial heat demand split
- 'known in pypsa-eur as: gas for industry, coal for industry, solid biomass for industry,
  H2 for industry, industry electricity, low-temperature heat for industry, process
  heat'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST is a bottom-up industry model resolving 60+ products/processes (clinker,
    flat & container glass, primary & secondary aluminium, oxygen & electric steel,
    coke, sinter, paper, ceramics, ammonia, adipic acid, chlorine), each with its
    own heat requirement.
  - Its end-use balance resolves process heating (and cooling) by temperature level,
    following the Rehfeldt et al. bottom-up estimation of heating and cooling demand
    in European industry — the reference for what a full temperature-banded heat balance
    looks like.
  - Process-specific technologies are distinguished from cross-cutting ones (steam
    & hot water systems serve many processes; furnace heat is process-specific), with
    technology data from IPPC BREF studies.
  - More than 10 energy carriers compete to serve each temperature level.
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://irees.de/wp-content/uploads/2020/06/1-031-16_Rehfeldt.pdf
  - https://github.com/fraunhofer-isi/forecast-sites
---
