/**
 * Draws the server's sector ellipses under the conversion graph's nodes and, on a dense graph,
 * shows component labels from `LABEL_ZOOM`. Compiler-owned so the SSR gallery draws the same.
 */
import type { ECharts } from "echarts"
import type { ChartTheme, SectorName } from "@/lib/registry/chart-tokens"
import { CHART_FONT, FONT } from "./theme"
import type { AfterRender } from "./types"

export const GRAPH_SECTORS_ID = "graph-sectors"
/** The id the compiler gives its graph series, so the hook can address it. */
export const GRAPH_SERIES_ID = "graph"
/** Above this many nodes the component labels hide at rest. */
export const DENSE_NODES = 60
/** A dense graph's component labels show from this roam zoom on. */
export const LABEL_ZOOM = 1.5

const FILL_OPACITY = 0.09
const STROKE_OPACITY = 0.45
const LABEL_GAP = 3
/** Width of the surface halo that keeps an edge under the label from cutting it. */
const LABEL_HALO = 3

export interface Ellipse {
  cx: number
  cy: number
  rx: number
  ry: number
}

export interface GraphSectorsInput {
  sectors: (Ellipse & { name: SectorName })[]
  theme: ChartTheme
  /** The non-bus nodes, whose labels a dense graph hides at rest. */
  componentNames: string[]
  dense: boolean
}

/** An ellipse in series coordinates as pixels: the centre mapped, each radius scaled by its axis. */
export function ellipsePixels(
  { cx, cy, rx, ry }: Ellipse,
  toPixel: (point: [number, number]) => number[],
): Ellipse {
  const [px, py] = toPixel([cx, cy])
  return {
    cx: px,
    cy: py,
    rx: Math.abs(toPixel([cx + rx, cy])[0] - px),
    ry: Math.abs(toPixel([cx, cy + ry])[1] - py),
  }
}

/** The point at 45 degrees up-left on the ellipse, pushed outward. */
export function labelAnchor({ cx, cy, rx, ry }: Ellipse): {
  x: number
  y: number
} {
  return {
    x: cx - rx * Math.SQRT1_2 - LABEL_GAP,
    y: cy - ry * Math.SQRT1_2 - LABEL_GAP,
  }
}

/** The graph series' roam zoom, 1 at rest. */
function roamZoom(chart: ECharts): number {
  const model = (
    chart as unknown as {
      getModel(): {
        getSeriesCount(): number
        getSeriesByIndex(i: number): {
          id?: string
          coordinateSystem: { getRoamTransform(): number[] }
        }
      }
    }
  ).getModel()
  for (let i = 0; i < model.getSeriesCount(); i++) {
    const series = model.getSeriesByIndex(i)
    if (series.id === GRAPH_SERIES_ID) return series.coordinateSystem.getRoamTransform()[0] ?? 1
  }
  throw new Error(`no series with id ${GRAPH_SERIES_ID}`)
}

type DataItem = { name?: string; label?: Record<string, unknown> } & Record<string, unknown>

function graphData(chart: ECharts): DataItem[] | undefined {
  const series = (chart.getOption() as { series?: { id?: string; data?: DataItem[] }[] }).series
  return series?.find((s) => s.id === GRAPH_SERIES_ID)?.data
}

export function graphSectorsHook({
  sectors,
  theme,
  componentNames,
  dense,
}: GraphSectorsInput): AfterRender {
  const components = new Set(componentNames)

  return (chart) => {
    const draw = () => {
      if (sectors.length === 0) return
      const toPixel = (point: [number, number]) =>
        chart.convertToPixel({ seriesId: GRAPH_SERIES_ID }, point) as number[]
      const children = sectors.flatMap((sector, i) => {
        const placed = ellipsePixels(sector, toPixel)
        const hue = theme.sectors[sector.name]
        const { x, y } = labelAnchor(placed)
        return [
          {
            type: "ellipse",
            id: `${GRAPH_SECTORS_ID}-${i}`,
            silent: true,
            z: -1,
            shape: placed,
            style: {
              fill: hue,
              fillOpacity: FILL_OPACITY,
              stroke: hue,
              strokeOpacity: STROKE_OPACITY,
              lineWidth: 1,
            },
          },
          {
            type: "text",
            id: `${GRAPH_SECTORS_ID}-${i}-label`,
            silent: true,
            z: -1,
            x,
            y,
            style: {
              text: sector.name,
              fill: theme.ink,
              stroke: theme.surface,
              lineWidth: LABEL_HALO,
              fontFamily: CHART_FONT,
              fontSize: FONT.text,
              fontWeight: FONT.emphasis,
              align: "right",
              verticalAlign: "bottom",
            },
          },
        ]
      })
      chart.setOption({
        graphic: [{ type: "group", id: GRAPH_SECTORS_ID, $action: "replace", children }],
      })
    }

    let shown = false
    const syncLabels = () => {
      if (!dense) return
      const show = roamZoom(chart) >= LABEL_ZOOM
      if (show === shown) return
      const data = graphData(chart)
      if (!data) throw new Error(`no data on series ${GRAPH_SERIES_ID}`)
      shown = show
      chart.setOption({
        series: [
          {
            id: GRAPH_SERIES_ID,
            data: data.map((d) =>
              d.name !== undefined && components.has(d.name)
                ? { ...d, label: { ...d.label, show } }
                : d,
            ),
          },
        ],
      })
    }

    const onRoam = () => {
      syncLabels()
      draw()
    }
    draw()
    syncLabels()
    chart.on("graphRoam", onRoam)
    return () => {
      chart.off("graphRoam", onRoam)
      if (sectors.length > 0 && !chart.isDisposed()) {
        chart.setOption({
          graphic: [{ id: GRAPH_SECTORS_ID, $action: "remove" }],
        })
      }
    }
  }
}
