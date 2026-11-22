/**
 * One compiler per chart form: `compileChart` turns the typed payload into the whole themed ECharts option.
 */
import { compileBar } from "./bar"
import { compileCapacityMap } from "./capacity-map"
import { compileConversionGraph } from "./conversion-graph"
import { compileCostTreemap } from "./cost-treemap"
import { compileDurationCurve } from "./duration-curve"
import { compileFacets, isFacetForm } from "./facets"
import { compileGeometry } from "./geometry"
import { compileGrid } from "./grid"
import { compileHeatmap } from "./heatmap"
import { compileLine } from "./line"
import { compileSankey } from "./sankey"
import type { ChartPayload, Compiled, CompileOptions, TablePayload } from "./types"

export type { ChartPayload, Compiled, CompileOptions } from "./types"

function compileTable(payload: TablePayload, options: CompileOptions): Compiled {
  const { form } = payload.definition
  if (payload.data.encoding.facet && isFacetForm(form)) return compileFacets(payload, options, form)
  switch (form) {
    case "bar":
    case "stacked_bar":
      return compileBar(payload, options)
    case "line":
    case "area":
      return compileLine(payload, options)
    case "duration_curve":
      return compileDurationCurve(payload, options)
    case "heatmap":
      return compileHeatmap(payload, options)
    default:
      throw new Error(`form "${form}" draws no table`)
  }
}

export function compileChart(payload: ChartPayload, options: CompileOptions): Compiled {
  const { data } = payload
  switch (data.kind) {
    case "table":
      return compileTable({ ...payload, data }, options)
    case "sankey":
      return compileSankey({ ...payload, data }, options)
    case "tree":
      return compileCostTreemap({ ...payload, data }, options)
    case "graph":
      return compileConversionGraph({ ...payload, data }, options)
    case "geo":
      return compileCapacityMap({ ...payload, data }, options)
    case "grid":
      return compileGrid({ ...payload, data }, options)
    case "geometry":
      return compileGeometry({ ...payload, data }, options)
  }
}
