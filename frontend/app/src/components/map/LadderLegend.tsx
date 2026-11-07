/** The glyph ladder's size references, in a cell sized by `maxRadiusPx` so the legend keeps its size as zoom steps the values. */
import type { LegendReferences } from "./glyphs"

/** Stroke padding around the reference cell, so a 1px circle stroke never clips. */
const PAD = 1
/** Gap between the reference cell and its labels, and between leader line and text. */
const LABEL_GAP = 6
/** Headroom above the cell for the largest circle's label, half the label font plus slack. */
const TOP_PAD = 6
const LINE_SAMPLE_PX = 28

/** An SVG path for the upper half of a circle of radius `r` centred at `(cx, cy)`, left point to right point through the top. */
function upperSemicirclePath(cx: number, cy: number, r: number): string {
  return `M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}`
}

export type FormatValue = (value: number, unit: string) => string

/** Both reference circles bottom-aligned on one baseline, each labelled through a leader line from its top. */
function CircleReferences({
  circles,
  split,
  unit,
  maxRadiusPx,
  format,
}: {
  circles: LegendReferences["circles"]
  split: boolean
  unit: string
  maxRadiusPx: number
  format: FormatValue
}) {
  const height = (split ? maxRadiusPx : 2 * maxRadiusPx) + 2 * PAD + TOP_PAD
  const baseline = height - PAD
  const cx = maxRadiusPx + PAD
  const labelX = 2 * maxRadiusPx + 2 * PAD + LABEL_GAP
  return (
    <svg width="100%" height={height} className="text-muted-foreground">
      {circles.map((c) => {
        const top = baseline - (split ? c.radiusPx : 2 * c.radiusPx)
        return (
          <g key={c.value}>
            {split ? (
              <path
                d={upperSemicirclePath(cx, baseline, c.radiusPx)}
                className="fill-none stroke-foreground/50"
              />
            ) : (
              <circle
                cx={cx}
                cy={baseline - c.radiusPx}
                r={c.radiusPx}
                className="fill-none stroke-foreground/50"
              />
            )}
            <line x1={cx} y1={top} x2={labelX - 3} y2={top} className="stroke-foreground/30" />
            <text x={labelX} y={top} dominantBaseline="central" className="fill-current text-2xs">
              {format(c.value, unit)}
            </text>
          </g>
        )
      })}
    </svg>
  )
}

export function LadderLegend(props: {
  circles: LegendReferences["circles"]
  line: LegendReferences["line"]
  /** Draw upper semicircles, the split glyph's positive half, instead of full circles. */
  split: boolean
  unit: string
  /** The line's unit when it differs from the circles'. */
  lineUnit?: string
  /** The reserved reference-cell radius, the largest the map can draw, independent of the current ladder values. */
  maxRadiusPx: number
  format: FormatValue
}) {
  const { circles, line, split, unit, lineUnit, maxRadiusPx, format } = props
  if (circles.length === 0 && !line) return null
  return (
    <div className="flex flex-col gap-1">
      {circles.length > 0 && (
        <CircleReferences
          circles={circles}
          split={split}
          unit={unit}
          maxRadiusPx={maxRadiusPx}
          format={format}
        />
      )}
      {line && (
        <div className="flex items-center gap-2 text-2xs text-muted-foreground">
          <svg data-slot="line-reference" width={LINE_SAMPLE_PX} height={12} className="shrink-0">
            <line
              x1={0}
              y1={6}
              x2={LINE_SAMPLE_PX}
              y2={6}
              strokeWidth={line.widthPx}
              className="stroke-foreground/50"
            />
          </svg>
          {format(line.value, lineUnit ?? unit)}
        </div>
      )}
    </div>
  )
}
