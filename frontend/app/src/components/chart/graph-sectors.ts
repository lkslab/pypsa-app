/**
 * Sector regions for the conversion graph. The compiler lays each sector's
 * nodes out inside an axis-aligned ellipse and lists the ellipses on the
 * series (`sectors`, in the series' own coordinates). Once ECharts has fitted
 * the view, this converts each ellipse to pixels and draws it under the nodes,
 * the sector's name at its upper left, and draws it again after a resize or a
 * roam (zoom, pan), since the view transform moves with both. A dense graph
 * keeps its component labels for the zoomed-in view (`detailLabels`). Plain
 * module, no React or DOM, so the headless gallery renderer draws the same regions.
 */
import type { ECharts } from "echarts"

export interface SectorRegion {
  name: string
  cx: number
  cy: number
  rx: number
  ry: number
  /** The sector's hue, resolved by the binding from the region's colorKey. */
  color?: string
}

/** What the house style hands the overlay: the ink, the label type and the region's opacities. */
export interface SectorStyle {
  ink: string
  surface: string
  fontFamily: string
  fontSize: number
  fontWeight: number | string
  fillOpacity: number
  strokeOpacity: number
}

const DEFAULT_STYLE: SectorStyle = {
  ink: "#1f2a36",
  surface: "#ffffff",
  fontFamily: "sans-serif",
  fontSize: 11,
  fontWeight: 500,
  fillOpacity: 0.09,
  strokeOpacity: 0.45,
}

const GRAPHIC_ID = "graph-sectors"
/** The name sits on the ellipse's upper-left diagonal, just outside it. */
const LABEL_DIAGONAL = Math.SQRT1_2
const LABEL_GAP = 3
/** A dense graph's component labels show from this roam zoom on. */
export const DETAIL_ZOOM = 1.5

type Element = Record<string, unknown>
type ToPixel = (x: number, y: number) => [number, number] | null

// What this reads off ECharts' model: internal but stable since 5.0.
interface ViewLike {
  /** ECharts 5's view: the roam zoom itself. */
  getZoom?: () => number
  /** ECharts 6's view: the roam transform, a 2×3 matrix whose first entry is the zoom. */
  getRoamTransform?: () => unknown
}

interface GraphSeriesModel {
  seriesIndex: number
  subType?: string
  option: { sectors?: unknown; sectorStyle?: unknown; detailLabels?: unknown; label?: unknown }
  coordinateSystem?: ViewLike
}

/** The view's roam zoom, 1 at rest or when it cannot be read. */
function viewZoom(view: ViewLike | undefined): number {
  const direct = view?.getZoom?.()
  if (typeof direct === "number") return direct
  const transform = view?.getRoamTransform?.()
  return Array.isArray(transform) && typeof transform[0] === "number" ? transform[0] : 1
}

interface ModelLike {
  getSeriesByIndex(i: number): GraphSeriesModel | undefined
  getSeriesCount(): number
}

function graphSeries(chart: ECharts): GraphSeriesModel[] {
  const accessor = (chart as unknown as { getModel?: () => ModelLike | undefined }).getModel
  const model = typeof accessor === "function" ? accessor.call(chart) : undefined
  const found: GraphSeriesModel[] = []
  if (!model) return found
  for (let i = 0; i < model.getSeriesCount(); i++) {
    const series = model.getSeriesByIndex(i)
    if (series?.subType === "graph" && Array.isArray(series.option.sectors)) found.push(series)
  }
  return found
}

function styleOf(series: GraphSeriesModel): SectorStyle {
  const raw = series.option.sectorStyle
  return raw && typeof raw === "object" ? { ...DEFAULT_STYLE, ...(raw as Partial<SectorStyle>) } : DEFAULT_STYLE
}

function isRegion(value: unknown): value is SectorRegion {
  if (!value || typeof value !== "object") return false
  const r = value as Record<string, unknown>
  return (
    typeof r.name === "string" &&
    [r.cx, r.cy, r.rx, r.ry].every((n) => typeof n === "number" && Number.isFinite(n))
  )
}

/**
 * The graphic elements of `regions`: one ellipse each, filled and stroked in
 * its hue at the style's opacities, under the series, and its name just
 * outside its upper left. `toPixel` maps series coordinates to the canvas; a
 * region it cannot place is skipped.
 */
export function sectorElements(regions: SectorRegion[], style: SectorStyle, toPixel: ToPixel, id: string): Element[] {
  return regions.flatMap((region, i) => {
    const centre = toPixel(region.cx, region.cy)
    const corner = toPixel(region.cx + region.rx, region.cy + region.ry)
    if (!centre || !corner) return []
    const [cx, cy] = centre
    const rx = Math.abs(corner[0] - cx)
    const ry = Math.abs(corner[1] - cy)
    const color = region.color ?? style.ink
    return [
      {
        type: "ellipse",
        id: `${id}-${i}`,
        silent: true,
        z: -1,
        shape: { cx, cy, rx, ry },
        style: { fill: color, fillOpacity: style.fillOpacity, stroke: color, strokeOpacity: style.strokeOpacity, lineWidth: 1 },
      },
      {
        type: "text",
        id: `${id}-${i}-label`,
        silent: true,
        z: -1,
        x: cx - rx * LABEL_DIAGONAL - LABEL_GAP,
        y: cy - ry * LABEL_DIAGONAL - LABEL_GAP,
        style: {
          text: region.name,
          fill: style.ink,
          fontFamily: style.fontFamily,
          fontSize: style.fontSize,
          fontWeight: style.fontWeight,
          align: "right",
          verticalAlign: "bottom",
        },
      },
    ]
  })
}

/**
 * Draws the sector regions of every graph in `chart`, after its option has
 * been set. A no-op for charts without one. Call again after a resize or a
 * roam, since the pixel positions move with the view.
 */
export function overlayGraphSectors(chart: ECharts): void {
  const found = graphSeries(chart)
  if (found.length === 0) return
  const children = found.flatMap((series) => {
    const regions = (series.option.sectors as unknown[]).filter(isRegion)
    const toPixel: ToPixel = (x, y) => {
      const point = chart.convertToPixel({ seriesIndex: series.seriesIndex }, [x, y]) as unknown
      return Array.isArray(point) && point.length >= 2 ? [Number(point[0]), Number(point[1])] : null
    }
    return sectorElements(regions, styleOf(series), toPixel, `${GRAPHIC_ID}-${series.seriesIndex}`)
  })
  chart.setOption({
    graphic: [{ type: "group", id: GRAPHIC_ID, children }],
  } as Parameters<ECharts["setOption"]>[0])
}

/**
 * On a dense graph the binding hides the component labels at rest
 * (`detailLabels` on the series); this shows them once the view is zoomed in
 * past `DETAIL_ZOOM` and hides them again on the way out. Call on roam.
 */
export function detailLabels(chart: ECharts): void {
  for (const series of graphSeries(chart)) {
    if (series.option.detailLabels !== true) continue
    const show = viewZoom(series.coordinateSystem) >= DETAIL_ZOOM
    const label = series.option.label
    const shown = !!label && typeof label === "object" && (label as { show?: unknown }).show === true
    if (show === shown) continue
    chart.setOption({ series: [{ seriesIndex: series.seriesIndex, label: { show } }] } as Parameters<ECharts["setOption"]>[0])
  }
}
