/**
 * One compiler per chart form: `compileChart` turns the typed payload into the whole themed ECharts option.
 */
import { compileBar } from "./bar"
import { compileCompareDelta } from "./compare-delta"
import { compileCompareDots } from "./compare-dots"
import { compileCompareScorecard } from "./compare-scorecard"
import { ENERGY_BALANCE, type CompareKnobs } from "./compare"
import { compileCapacityMap } from "./capacity-map"
import { compileConversionGraph } from "./conversion-graph"
import { compileCostTreemap } from "./cost-treemap"
import { compileDispatch } from "./dispatch"
import { compileDurationCurve } from "./duration-curve"
import { compileFacets, isFacetForm } from "./facets"
import { compileGeometry } from "./geometry"
import { compileGrid } from "./grid"
import { compileHeatmap } from "./heatmap"
import { compileLine } from "./line"
import { compileSankey } from "./sankey"
import type { ChartPayload, Compiled, CompileOptions, TablePayload } from "./types"

export type { ChartPayload, Compiled, CompileOptions } from "./types"

const DEFAULT_KNOBS: CompareKnobs = {
  metric: "system_cost",
  relative: "absolute",
  curve: "duration",
}

function compileCompare(payload: TablePayload, knobs: CompareKnobs, options: CompileOptions) {
  const { form } = payload.definition
  switch (form) {
    case "stacked": {
      if (payload.data.encoding.facet) return compileFacets(payload, options, "stacked")
      return compileBar(payload, options, {
        net: knobs.metric !== ENERGY_BALANCE,
        share: knobs.relative === "share",
      })
    }
    case "delta":
      return compileCompareDelta(payload, knobs, options)
    case "dots":
      return compileCompareDots(payload, knobs, options)
    case "scorecard":
      return compileCompareScorecard(payload, knobs, options)
    case "lines":
      return knobs.curve === "monthly"
        ? compileLine(payload, options)
        : compileDurationCurve(payload, options)
    default:
      throw new Error(`form "${form}" draws no compare table`)
  }
}

function compileTable(payload: TablePayload, options: CompileOptions): Compiled {
  const { definition } = payload
  if (definition.source === "compare")
    return compileCompare(payload, definition.query ?? DEFAULT_KNOBS, options)
  const { form } = definition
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
    case "dispatch":
      return compileDispatch({ ...payload, data }, options)
  }
}
