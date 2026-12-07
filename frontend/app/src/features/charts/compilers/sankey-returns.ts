/**
 * Draws a pipe under the sankey for each cut loop edge the server lists as `returns`.
 * Compiler-owned so the SSR gallery draws the same pipes.
 */
import type { ECElementEvent, ECharts, GraphicComponentOption } from "echarts"
import { mix } from "@/lib/registry/colour"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { ChartPalette } from "../palette"
import { graphicGroup } from "./graphic-group"
import { CHART_FONT, FONT } from "./theme"
import type { AfterRender } from "./types"

export const SANKEY_RETURNS_ID = "sankey-returns"
/** The id the compiler gives its sankey series, so the hook can merge margins into it. */
export const SANKEY_SERIES_ID = "sankey"

const LANE_GAP = 8
const TURN = 28
/** How far a cubic U-turn's crown gets, as a share of its control points' reach. */
const CROWN = 0.75
const MIN_WIDTH = 2
const CASING = 1
const CASING_OPACITY = 0.86
const TINT = 0.45
const CAPTION_HALO = 3
const BLUR = 0.1

export interface NodeBox {
  x: number
  y: number
  dx: number
  dy: number
  value: number
}

export interface LayoutBox {
  x: number
  y: number
  width: number
  height: number
}

export interface ReturnInput {
  source: string
  target: string
  value: number
  carrier: string
}

export interface Lane extends ReturnInput {
  width: number
  /** Canvas points: where the pipe leaves the source, enters the target, and the lane's centre line. */
  sx: number
  sy: number
  tx: number
  ty: number
  y: number
  reach: number
}

const px = (value: number) => Math.round(value * 100) / 100

/**
 * Lanes for `returns` over placed `boxes` (relative to `layoutBox`, as ECharts
 * keeps them), widest first as given. `need` is the room the pipes take
 * outside the box: the depth of the lanes below it and how far the U-turns
 * reach past its left and right edges.
 */
export function returnLanes(
  returns: readonly ReturnInput[],
  boxes: ReadonlyMap<string, NodeBox>,
  layoutBox: LayoutBox,
): { lanes: Lane[]; need: { bottom: number; left: number; right: number } } {
  const floor = layoutBox.y + layoutBox.height
  const lanes: Lane[] = []
  let laneTop = floor + LANE_GAP
  let right = 0
  let left = 0
  for (const link of returns) {
    const source = boxes.get(link.source)
    const target = boxes.get(link.target)
    if (!source || !target)
      throw new Error(`return ${link.source} -> ${link.target} is not laid out`)
    if (!(link.value > 0) || !(source.value > 0)) continue
    const width = Math.max(MIN_WIDTH, (link.value / source.value) * source.dy)
    const sx = layoutBox.x + source.x + source.dx
    const tx = layoutBox.x + target.x
    const reach = Math.max(TURN, width)
    const crown = CROWN * reach + width / 2 + CASING
    right = Math.max(right, sx + crown - (layoutBox.x + layoutBox.width))
    left = Math.max(left, layoutBox.x - (tx - crown))
    lanes.push({
      ...link,
      width: px(width),
      sx: px(sx),
      sy: px(layoutBox.y + source.y + source.dy - width / 2),
      tx: px(tx),
      ty: px(layoutBox.y + target.y + target.dy - width / 2),
      y: px(laneTop + width / 2),
      reach: px(reach),
    })
    laneTop += width + LANE_GAP
  }
  return {
    lanes,
    need: {
      bottom: lanes.length ? px(laneTop - floor) : 0,
      left: px(Math.max(0, left)),
      right: px(Math.max(0, right)),
    },
  }
}

const BEND_STEPS = 24

/** The cubic from `p0` to `p3` as `BEND_STEPS` points after `p0`. */
function bend(p0: Point, p1: Point, p2: Point, p3: Point): Point[] {
  return Array.from({ length: BEND_STEPS }, (_, i) => {
    const t = (i + 1) / BEND_STEPS
    const u = 1 - t
    const at = (k: 0 | 1) =>
      u ** 3 * p0[k] + 3 * u ** 2 * t * p1[k] + 3 * u * t ** 2 * p2[k] + t ** 3 * p3[k]
    return [at(0), at(1)]
  })
}

type Point = [number, number]

/** The pipe as one polyline (ECharts' graphic component has no free-form path), so no join overlaps or leaves a seam. */
export function pipePoints(lane: Lane): Point[] {
  const { sx, sy, tx, ty, y, reach } = lane
  return [
    [sx, sy],
    ...bend([sx, sy], [sx + reach, sy], [sx + reach, y], [sx, y]),
    [tx, y],
    ...bend([tx, y], [tx - reach, y], [tx - reach, ty], [tx, ty]),
  ]
}

// What this reads off ECharts' model: internal but stable since 5.0.
interface SankeyModel {
  subType?: string
  layoutInfo?: LayoutBox
  option: { bottom?: unknown; left?: unknown; right?: unknown }
  getData(): {
    count(): number
    getName(i: number): string
    getItemLayout(i: number): NodeBox | undefined
  }
}

function findSankey(chart: ECharts): SankeyModel | undefined {
  const model = (
    chart as unknown as {
      getModel(): {
        getSeriesCount(): number
        getSeriesByIndex(i: number): SankeyModel | undefined
      }
    }
  ).getModel()
  for (let i = 0; i < model.getSeriesCount(); i++) {
    const series = model.getSeriesByIndex(i)
    if (series?.subType === "sankey") return series
  }
  return undefined
}

function placed(series: SankeyModel): Map<string, NodeBox> {
  const data = series.getData()
  const boxes = new Map<string, NodeBox>()
  for (let i = 0; i < data.count(); i++) {
    const layout = data.getItemLayout(i)
    if (layout) boxes.set(data.getName(i), layout)
  }
  return boxes
}

const margin = (value: unknown) => (typeof value === "number" ? value : 0)

/** Pipes under the diagram for `returns`, drawn after each render and faded along with the sankey's hover. */
export function sankeyReturnsHook(
  returns: readonly ReturnInput[],
  palette: ChartPalette,
  theme: ChartTheme,
  formatValue: (value: number) => string,
): AfterRender {
  return (chart) => {
    const group = graphicGroup(chart, SANKEY_RETURNS_ID)
    let hovered: { kind: "node"; name: string } | { kind: "link" } | null = null
    let drawn: { lane: Lane; ids: Map<string, number> }[] = []

    const fade = (lane: Lane) => {
      if (hovered === null) return false
      return (
        hovered.kind === "link" || (lane.source !== hovered.name && lane.target !== hovered.name)
      )
    }

    const draw = () => {
      let series = findSankey(chart)
      if (!series?.layoutInfo) return
      let result = returnLanes(returns, placed(series), series.layoutInfo)
      const box = series.layoutInfo
      const short = {
        bottom: result.need.bottom - (chart.getHeight() - (box.y + box.height)),
        right: result.need.right - (chart.getWidth() - (box.x + box.width)),
        left: result.need.left - box.x,
      }
      const push: Record<string, number> = {}
      if (short.bottom > 0) push.bottom = px(margin(series.option.bottom) + short.bottom)
      if (short.right > 0) push.right = px(margin(series.option.right) + short.right)
      if (short.left > 0) push.left = px(margin(series.option.left) + short.left)
      if (Object.keys(push).length > 0) {
        chart.setOption({ series: [{ id: SANKEY_SERIES_ID, ...push }] })
        series = findSankey(chart)
        if (!series?.layoutInfo) return
        result = returnLanes(returns, placed(series), series.layoutInfo)
      }
      drawn = []
      const lanes = result.lanes
      group.draw((groupId) =>
        lanes.flatMap((lane, i): GraphicComponentOption[] => {
          const id = `${groupId}-${i}`
          const opacity = fade(lane) ? BLUR : 1
          const ids = new Map<string, number>()
          const el = (suffix: string, base: number, spec: Record<string, unknown>) => {
            ids.set(`${id}-${suffix}`, base)
            return { id: `${id}-${suffix}`, silent: true, ...spec }
          }
          const core = mix(palette.colorFor(lane.carrier, "carrier"), theme.surface, TINT)
          const half = Math.max(5, Math.min(lane.width / 2, 7))
          const ax = (lane.sx + lane.tx) / 2
          const stroke = (
            suffix: string,
            color: string,
            lineWidth: number,
            base: number,
            faded: boolean,
          ) => [
            el(suffix, base, {
              type: "polyline",
              shape: { points: pipePoints(lane) },
              z: 1,
              style: {
                fill: "none",
                stroke: color,
                lineWidth,
                lineCap: "butt",
                lineJoin: "round",
                opacity: faded ? BLUR : base,
              },
            }),
          ]
          drawn.push({ lane, ids })
          return [
            ...stroke("casing", theme.ink, lane.width + 2 * CASING, CASING_OPACITY, fade(lane)),
            ...stroke("core", core, lane.width, 1, fade(lane)),
            el("arrow", 1, {
              type: "polygon",
              z: 2,
              shape: {
                points: [
                  [ax + half, lane.y - half],
                  [ax + half, lane.y + half],
                  [ax - half, lane.y],
                ],
              },
              style: {
                fill: core,
                stroke: theme.ink,
                lineWidth: CASING,
                opacity,
              },
            }),
            el("label", 1, {
              type: "text",
              z: 2,
              x: ax + half + 6,
              y: lane.y,
              style: {
                text: formatValue(lane.value),
                fill: theme.ink,
                stroke: theme.surface,
                lineWidth: CAPTION_HALO,
                fontFamily: CHART_FONT,
                fontSize: FONT.text,
                verticalAlign: "middle",
                opacity,
              },
            }),
          ]
        }),
      )
    }

    const applyFade = () => {
      const wanted = new Map<string, number>()
      for (const { lane, ids } of drawn) {
        for (const [id, base] of ids) wanted.set(id, fade(lane) ? BLUR : base)
      }
      chart.getZr().storage.traverse((element) => {
        const opacity = wanted.get(String(element.id))
        const target = element as unknown as {
          style?: { opacity?: number }
          setStyle?: (key: "opacity", value: number) => void
        }
        if (opacity !== undefined && target.setStyle && target.style?.opacity !== opacity)
          target.setStyle("opacity", opacity)
      })
    }
    const over = (event: ECElementEvent) => {
      hovered =
        event.dataType === "node" ? { kind: "node", name: String(event.name) } : { kind: "link" }
      applyFade()
    }
    const out = () => {
      hovered = null
      applyFade()
    }

    chart.on("mouseover", { seriesType: "sankey" }, over as (event: unknown) => void)
    chart.on("mouseout", { seriesType: "sankey" }, out)
    draw()

    return () => {
      chart.off("mouseover", over as (event: unknown) => void)
      chart.off("mouseout", out)
      group.remove()
    }
  }
}
