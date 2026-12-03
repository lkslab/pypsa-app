/** The shared style pass: a definition's axis range, legend and height knobs applied to a compiled option. */
import { MAX_HEIGHT, MIN_HEIGHT } from "../compilers/axes"
import { legendHeight, legendRows, legendWidth } from "../compilers/legend"
import { SECONDARY_AXIS } from "../compilers/line"
import { seriesDimension } from "../compilers/series"
import type { ChartPayload, Compiled, CompileOptions } from "../compilers/types"
import { cloneOption } from "./patch"

type Obj = Record<string, unknown>
type AxisStyle = { min?: number | null; max?: number | null; log?: boolean }

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v)
const asList = (v: unknown): Obj[] =>
  (Array.isArray(v) ? v : v === undefined ? [] : [v]).filter(isObj)

/** The series types that plot against cartesian axes. */
const CARTESIAN = new Set(["bar", "line", "scatter", "effectScatter"])

/** The finite numbers `series` plots on its `dim` axis. */
function plotted(series: Obj, dim: "x" | "y"): number[] {
  const data = Array.isArray(series.data) ? series.data : []
  const encode = isObj(series.encode) ? series.encode[dim] : undefined
  const at = typeof encode === "number" ? encode : dim === "x" ? 0 : 1
  const out: number[] = []
  for (const item of data) {
    const value = isObj(item) && "value" in item ? item.value : item
    const cell = Array.isArray(value) ? value[at] : value
    if (typeof cell === "number" && Number.isFinite(cell)) out.push(cell)
  }
  return out
}

/** Every finite value plotted on the `dim` axis at `index`. */
function valuesOn(option: Obj, dim: "x" | "y", index: number): number[] {
  const key = dim === "x" ? "xAxisIndex" : "yAxisIndex"
  return asList(option.series)
    .filter((s) => typeof s.type === "string" && CARTESIAN.has(s.type))
    .filter((s) => (typeof s[key] === "number" ? s[key] : 0) === index)
    .flatMap((s) => plotted(s, dim))
}

function styleAxis(axis: Obj, style: AxisStyle, values: number[]): void {
  if (axis.type !== "value" && axis.type !== "log") return
  const { min, max, log } = style
  if (typeof min === "number") axis.min = min
  if (typeof max === "number") axis.max = max
  const positive =
    values.length > 0 &&
    values.every((v) => v > 0) &&
    (typeof min !== "number" || min > 0) &&
    (typeof max !== "number" || max > 0)
  if (log && positive) {
    axis.type = "log"
    // The compilers' zero-based bounds and fixed step mean nothing on a log scale.
    if (typeof min !== "number") delete axis.min
    if (typeof max !== "number") delete axis.max
  }
  if (typeof min === "number" || typeof max === "number" || (log && positive)) delete axis.interval
}

function applyAxes(option: Obj, axes: NonNullable<ChartPayload["definition"]["style"]>["axes"]) {
  if (!axes) return
  const xs = asList(option.xAxis)
  const ys = asList(option.yAxis)
  // Horizontal bars put the value axis on x, but the knobs follow the data roles.
  const swapped = xs[0]?.type === "value" && ys[0]?.type === "category"
  const targets: [Obj[], "x" | "y", AxisStyle | null | undefined][] = [
    [xs, "x", swapped ? axes.y : axes.x],
    [ys.filter((y) => y.id !== SECONDARY_AXIS), "y", swapped ? axes.x : axes.y],
    [ys.filter((y) => y.id === SECONDARY_AXIS), "y", axes.y2],
  ]
  for (const [list, dim, style] of targets) {
    if (!style) continue
    for (const axis of list) {
      const all = dim === "x" ? xs : ys
      styleAxis(axis, style, valuesOn(option, dim, all.indexOf(axis)))
    }
  }
}

/** The dimension the legend's names are labelled in, as the form drew them. */
function legendDimension({ data }: ChartPayload): string {
  switch (data.kind) {
    case "table":
      return seriesDimension(data.encoding)
    case "geo":
      return "carrier"
    case "geometry":
      return data.category ?? "total"
    default:
      return "total"
  }
}

/** Moves the legend off the bottom or removes it. */
function applyLegend(
  option: Obj,
  placement: "right" | "hidden",
  payload: ChartPayload,
  options: CompileOptions,
): number {
  const legend = option.legend
  if (!isObj(legend)) return 0
  const names = (Array.isArray(legend.data) ? legend.data : []).map((entry) =>
    typeof entry === "string" ? entry : String((entry as Obj).name ?? ""),
  )
  const dimension = legendDimension(payload)
  const labels = names.map((name) => options.palette.nameFor(name, dimension))
  const freed = legendHeight(legendRows(labels, options.width))
  const grids = asList(option.grid)
  for (const grid of grids) {
    if (typeof grid.bottom === "number") grid.bottom = Math.max(0, grid.bottom - freed)
  }
  // Map forms reserve the legend's height in the geo box instead.
  for (const geo of asList(option.geo)) {
    if (typeof geo.bottom === "number") geo.bottom = Math.max(0, geo.bottom - freed)
  }

  if (placement === "hidden") {
    delete option.legend
    return freed
  }
  Object.assign(legend, { orient: "vertical", right: 0, top: "middle" })
  delete legend.left
  delete legend.bottom
  const room = legendWidth(labels)
  const shrink = Math.max(0.1, (options.width - room) / options.width)
  for (const grid of grids) {
    if (typeof grid.right === "number") grid.right += room
    else for (const key of ["left", "width"]) scalePercent(grid, key, shrink)
  }
  for (const title of asList(option.title)) scalePercent(title, "left", shrink)
  return freed
}

/** Scales a `"12.5%"` field of `target` by `factor`. */
function scalePercent(target: Obj, key: string, factor: number): void {
  const value = target[key]
  if (typeof value !== "string" || !value.endsWith("%")) return
  target[key] = `${Number((parseFloat(value) * factor).toFixed(4))}%`
}

export function applyStyle(
  compiled: Compiled,
  payload: ChartPayload,
  options: CompileOptions,
): Compiled {
  const style = payload.definition.style
  if (!style) return compiled
  const option = cloneOption(compiled.option) as Obj
  let height = compiled.height

  applyAxes(option, style.axes)
  if (style.legend === "right" || style.legend === "hidden") {
    const freed = applyLegend(option, style.legend, payload, options)
    if (options.height === undefined) height -= freed
  }
  if (typeof style.height === "number" && options.height === undefined) {
    height = Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, style.height))
  }
  return { ...compiled, option: option as Compiled["option"], height }
}
