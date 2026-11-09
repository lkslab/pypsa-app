"""Charts as definitions (source, form, query, networks), rendered to typed
payloads that the client compiles and draws.

A payload is typed data, never an ECharts option. `ChartDefinition`
validators read the values given, never `model_fields_set`. The committed
gallery (`make chart-gallery`) is the render proof.
"""
