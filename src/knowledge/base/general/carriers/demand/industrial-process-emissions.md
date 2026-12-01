---
id: industrial-process-emissions
title: Industrial process emissions
summary: 'CO2 released by chemistry rather than combustion — cement calcination, steel
  reduction, ammonia synthesis, steam cracking — represented as a fixed emission stream
  that can be vented or captured, independent of fuel choice.

  '
when_to_use:
- process emissions from cement or steel
- calcination CO2
- capture industrial process CO2
- cement CCS
- non-combustion industrial emissions
- feedstock emissions from petrochemicals
- industry CO2 that cannot be electrified away
- process emissions carbon capture
- 'known in pypsa-eur as: process emissions, process emissions CC, process emissions
  to stored, process emissions to atmosphere'
reference_taxonomy:
  framework: FORECAST (Fraunhofer ISI)
  concepts:
  - FORECAST's 60+ product/process resolution (clinker, oxygen & electric steel, primary
    & secondary aluminium, ammonia, adipic acid, chlorine, glass, ceramics, coke,
    sinter) ties process emissions to physical production tonnages (PRODCOM/UN), so
    route shifts change them mechanically.
  - Process-specific technologies are distinguished from cross-cutting ones, with
    abatement options (EEMs) diffusing through explicit stock turnover — process emissions
    fall only as capital turns over.
  - The end-use balance separates energy-related from process-related CO2, matching
    the process/energy split both PyPSA models implement.
  sources:
  - https://www.forecast-model.eu/forecast-en/content/methodology.php
  - https://www.sciencedirect.com/science/article/pii/S2211467X18300890
  - https://irees.de/wp-content/uploads/2020/06/1-031-16_Rehfeldt.pdf
  - https://github.com/fraunhofer-isi/forecast-sites
---
