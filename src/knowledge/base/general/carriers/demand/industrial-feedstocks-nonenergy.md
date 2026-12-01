---
id: industrial-feedstocks-nonenergy
title: Industrial feedstocks and non-energy demand (naphtha/HVC, ammonia)
summary: 'Fuels consumed as raw material rather than for energy — naphtha for high-value
  chemicals (plastics), natural gas / hydrogen for ammonia synthesis, methanol and
  chlorine chemistry — where the carbon/hydrogen ends up in products, not (immediately)
  in the flue gas.

  '
when_to_use:
- naphtha demand for plastics
- high value chemicals HVC
- non-energy use of fuels
- ammonia feedstock / fertilizer industry demand
- green ammonia for industry
- petrochemical feedstock
- plastics recycling impact on oil demand
- methanol or chlorine industry demand
- where does industrial oil demand go
- 'known in pypsa-eur as: H2 for industry, naphtha for industry'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST resolves feedstock-heavy products explicitly among its 60+ products/processes
    — ammonia, adipic acid, chlorine — driven by physical production tonnages (PRODCOM/UN
    statistics).
  - Non-energy/feedstock use is separated from energetic use per process, so route
    switches (e.g. green ammonia) change feedstock and energy demand consistently.
  - More than 10 energy carriers are tracked, letting naphtha, methane-as-feedstock
    and hydrogen be distinct.
  - Process-specific technologies (e.g. steam crackers, Haber-Bosch) are distinguished
    from cross-cutting ones, with data from IPPC BREF studies.
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://irees.de/wp-content/uploads/2020/06/1-031-16_Rehfeldt.pdf
  - https://github.com/fraunhofer-isi/forecast-sites
---
