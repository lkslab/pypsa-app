---
id: chemicals-demand
title: Chemicals industry demand (basic chemicals, ammonia, HVC, methanol, chlorine,
  pharma)
summary: 'Energy and feedstock demand of the chemical and petrochemical industry —
  ammonia (Haber-Bosch), high-value chemicals/plastics (HVC, naphtha feedstock), methanol,
  chlorine, other and pharmaceutical chemicals — with process and feedstock emissions.

  '
when_to_use:
- add chemical industry / petrochemical demand
- ammonia demand, green ammonia, Haber-Bosch, fertiliser production
- plastics / high value chemicals / HVC / naphtha feedstock
- steam cracker, olefins, ethylene demand
- methanol demand in industry
- chlorine / chlor-alkali electricity demand
- plastic recycling (mechanical / chemical) scenarios
- pharma / pharmaceutical industry energy
- industrial feedstock emissions
- 'known in pypsa-eur as: industry methanol, non-sequestered HVC, HVC to air, methanol-to-olefins/aromatics'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - 'chemicals modelled as individual product processes with tonnage drivers: ammonia,
    chlorine, adipic acid, carbon black, soda ash etc., not one aggregate'
  - feedstock (non-energy) use separated from energy use per process
  - temperature-banded process heat allows fuel switching per band — not represented
    in pypsa-eur, where each sector has a fixed carrier split
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://github.com/fraunhofer-isi/forecast-sites
---
