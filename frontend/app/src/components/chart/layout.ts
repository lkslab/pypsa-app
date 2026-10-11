/**
 * The one collision-free layout pass every chart option runs through inside
 * `EChart`, right before `setOption`, so a chat-rendered figure and a report
 * chart draw from the identical rect math instead of each hand-tuning grid
 * pixels. It reserves fixed bands at the canvas edges for the chrome the
 * frame doesn't own outright: a top band for a scrollable legend, a bottom
 * band for a slider `dataZoom`. The grid's own rect starts at those band
 * edges and ECharts' `outerBounds` mechanism (see
 * `node_modules/echarts/lib/coord/cartesian/Grid.js`,
 * `prepareOuterBounds`/`layOutGridByOuterBounds`) shrinks it further inward
 * so axis names and labels never draw past the reserved edges.
 */
import type { EChartsOption } from "./EChart"

const LEGEND_BAND = 32
const SLIDER_BAND = 40
const EDGE = 8

const LEGEND_POSITION_KEYS = ["left", "right", "top", "bottom", "width", "height", "orient"]
const SLIDER_POSITION_KEYS = ["left", "right", "top", "bottom", "width", "height"]

type Obj = Record<string, unknown>

function asList<T>(value: T | T[] | undefined): T[] {
  if (Array.isArray(value)) return value
  return value !== undefined ? [value] : []
}

function omit(value: Obj, keys: readonly string[]): Obj {
  const result: Obj = {}
  for (const [key, val] of Object.entries(value)) {
    if (!keys.includes(key)) result[key] = val
  }
  return result
}

function layoutLegend(legend: Obj): Obj {
  return {
    ...omit(legend, LEGEND_POSITION_KEYS),
    type: "scroll",
    orient: "horizontal",
    top: 0,
    left: "center",
  }
}

/** ECharts defaults an entry with no `type` to a slider (see
 *  `installCommon.js`'s own default), so a type-less entry needs the same band. */
function isSlider(entry: Obj): boolean {
  return entry.type === "slider" || entry.type === undefined
}

function layoutSlider(slider: Obj): Obj {
  return {
    ...omit(slider, SLIDER_POSITION_KEYS),
    left: EDGE,
    right: EDGE,
    bottom: 4,
    height: 24,
  }
}

interface Band {
  left: number
  right: number
  top: number
  bottom: number
}

function bandFor(hasLegend: boolean, hasSlider: boolean): Band {
  return {
    left: EDGE,
    right: EDGE,
    top: EDGE + (hasLegend ? LEGEND_BAND : 0),
    bottom: EDGE + (hasSlider ? SLIDER_BAND : 0),
  }
}

/** The single-grid case: the band rect wholesale replaces whatever the grid
 *  carried, since there is only one grid and it fills the whole reserved area. */
function bandGrid(band: Band): Obj {
  return {
    left: band.left,
    right: band.right,
    top: band.top,
    bottom: band.bottom,
    outerBoundsMode: "auto",
    outerBoundsContain: "all",
    outerBounds: { ...band },
  }
}

/** The multi-grid case (agent subplots): each grid keeps its own rect, only
 *  `containLabel` is dropped and the shared band becomes its `outerBounds`,
 *  so no subplot's axis labels overflow into the reserved chrome. */
function subplotGrid(grid: Obj, band: Band): Obj {
  const { containLabel: _containLabel, ...rest } = grid
  return {
    ...rest,
    outerBoundsContain: "all",
    outerBounds: { ...band },
  }
}

export function layoutOption(option: EChartsOption): EChartsOption {
  const source = option as unknown as Obj
  const { title: _title, ...rest } = source

  const hasLegend = rest.legend !== undefined
  const dataZoomIsArray = Array.isArray(rest.dataZoom)
  const dataZoomList = asList<Obj>(rest.dataZoom as Obj | Obj[] | undefined)
  const hasSlider = dataZoomList.some(isSlider)
  const band = bandFor(hasLegend, hasSlider)

  if (hasLegend) {
    rest.legend = Array.isArray(rest.legend)
      ? (rest.legend as Obj[]).map(layoutLegend)
      : layoutLegend(rest.legend as Obj)
  }

  if (rest.dataZoom !== undefined) {
    const banded = dataZoomList.map((entry) => (isSlider(entry) ? layoutSlider(entry) : entry))
    rest.dataZoom = dataZoomIsArray ? banded : banded[0]
  }

  const gridList = asList<Obj>(rest.grid as Obj | Obj[] | undefined)
  rest.grid = gridList.length <= 1 ? bandGrid(band) : gridList.map((grid) => subplotGrid(grid, band))

  return rest as unknown as EChartsOption
}
