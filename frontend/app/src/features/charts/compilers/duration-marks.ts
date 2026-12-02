/** Marks on a duration curve: a dashed mean per series, and a labelled line per threshold. */
import type { LineSeriesOption } from "echarts"
import type { ChartStyle } from "../style"
import { formatNumber, formatQuantity } from "../format"
import { FONT, INK, textStyle } from "./theme"

/** The marks a chart definition carries; only the statistics variant has them. */
export const marksOf = (definition: object): DurationMarks | null =>
  "marks" in definition ? ((definition.marks as DurationMarks | null) ?? null) : null

export interface DurationMarks {
  mean?: boolean
  above?: number[]
  below?: number[]
}

/** One series' values sorted descending, under the name its curve carries. */
export interface MarkCurve {
  name: string
  values: number[]
}

export interface ThresholdLabel {
  name: string
  /** The share of snapshots above (or below) the threshold, in percent. */
  share: number
  /** Where the sorted curve crosses the threshold on the share axis. */
  x: number
  text: string
}

export interface Threshold {
  kind: "above" | "below"
  value: number
  /** Whether the line is inside the curves' y range; outside, no line is drawn. */
  line: boolean
  /** The y the labels sit at: the threshold, held to the y range. */
  y: number
  labels: ThresholdLabel[]
}

export interface MarkGeometry {
  means: { name: string; y: number }[]
  thresholds: Threshold[]
}

const mean = (values: number[]): number => values.reduce((sum, v) => sum + v, 0) / values.length

/** The marks' positions on the curves, and the y range spanning all of them. */
export function markGeometry(curves: MarkCurve[], marks: DurationMarks): MarkGeometry {
  // Each curve is sorted descending, so its extent is at its ends.
  const low = Math.min(...curves.map((curve) => curve.values[curve.values.length - 1]))
  const high = Math.max(...curves.map((curve) => curve.values[0]))
  const means = marks.mean ? curves.map(({ name, values }) => ({ name, y: mean(values) })) : []
  const threshold = (kind: "above" | "below", value: number): Threshold => {
    const sign = kind === "above" ? ">" : "<"
    return {
      kind,
      value,
      line: value >= low && value <= high,
      y: Math.min(high, Math.max(low, value)),
      labels: curves.map(({ name, values }) => {
        const count = values.filter((v) => (kind === "above" ? v > value : v < value)).length
        const share = (100 * count) / values.length
        return {
          name,
          share,
          // The curve is descending: it is above up to `share`, below from `100 - share` on.
          x: kind === "above" ? share : 100 - share,
          text: `${sign}${formatNumber(value)}: ${Math.round(share)} %`,
        }
      }),
    }
  }
  return {
    means,
    thresholds: [
      ...(marks.above ?? []).map((value) => threshold("above", value)),
      ...(marks.below ?? []).map((value) => threshold("below", value)),
    ],
  }
}

const LABEL_STEP = 13
const LABEL_GAP = 6

/** The marks as mark lines and mark points on the curves' series. */
export function applyMarks(
  series: LineSeriesOption[],
  curves: MarkCurve[],
  marks: DurationMarks,
  unit: string | null | undefined,
  style: ChartStyle,
  seriesDim: string,
): void {
  const { theme } = style
  const geometry = markGeometry(curves, marks)
  const halo = { textBorderColor: theme.surface, textBorderWidth: INK.halo }
  series.forEach((entry, index) => {
    const color = style.colorFor(curves[index].name, seriesDim)
    const lines: NonNullable<LineSeriesOption["markLine"]>["data"] = []
    const mine = geometry.means.find((m) => m.name === curves[index].name)
    if (mine)
      lines.push({
        yAxis: mine.y,
        lineStyle: { color, width: INK.edge, type: "dashed" },
        label: {
          show: true,
          formatter: formatQuantity(mine.y, unit),
          position: "insideEndTop",
          ...textStyle(theme, FONT.text, color),
          ...halo,
        },
      })
    if (lines.length > 0)
      entry.markLine = { symbol: "none", silent: true, animation: false, data: lines }
    // A "none" symbol draws no element for the label to hang off; a zero-size circle does.
    const sample = 100 / Math.max(curves[index].values.length, 1)
    entry.markPoint = {
      symbol: "circle",
      symbolSize: 0,
      silent: true,
      animation: false,
      data: geometry.thresholds.map((t) => {
        // Close thresholds would stack their labels flush; lift each above the ones under it.
        const rank = geometry.thresholds.filter((o) => o.y < t.y).length
        const label = t.labels[index]
        return {
          name: label.text,
          // The sampled crossing sits up to one sample left of the drawn one; start past it.
          coord: [label.x + (label.x > 50 ? -sample : sample), t.y],
          label: {
            show: true,
            formatter: label.text,
            // Beside the crossing and above its line; flipped near the right edge to stay inside.
            position: label.x > 50 ? "left" : "right",
            align: label.x > 50 ? "right" : "left",
            verticalAlign: "bottom",
            offset: [
              label.x > 50 ? -LABEL_GAP : LABEL_GAP,
              -LABEL_GAP - (rank + index) * LABEL_STEP,
            ],
            ...textStyle(theme, FONT.text, color),
            ...halo,
          },
        }
      }),
    }
  })
  // The threshold lines hang off their own legend-less series, so hiding a curve keeps them.
  const thresholdLines = geometry.thresholds
    .filter((t) => t.line)
    .map((t) => ({
      yAxis: t.value,
      lineStyle: { color: theme.muted, width: INK.seam, type: "solid" as const },
      label: { show: false },
    }))
  if (thresholdLines.length > 0)
    series.push({
      type: "line",
      silent: true,
      data: [],
      markLine: { symbol: "none", silent: true, animation: false, data: thresholdLines },
    })
}
