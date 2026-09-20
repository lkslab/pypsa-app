/**
 * The map lens' legend: carrier swatches with visibility toggles, plus the
 * area-true size references for the current bus and branch metrics. Plain
 * data props, no state, no harness needed.
 *
 * The size references nest bottom-aligned in one cell sized by `maxRadiusPx`,
 * not by the drawn radii, so the card keeps its size while zoom and pan step
 * the reference values along the ladder.
 */
import { CarrierSwatch } from "@/components/ComponentValue"
import { cn } from "@/lib/utils"
import { formatValue } from "./model"

export interface LegendEntry {
  carrier: string
  name: string
  color: string
  hidden: boolean
}

export interface LegendReferences {
  circles: { value: number; radiusPx: number }[]
  line: { value: number; widthPx: number } | null
}

export interface LegendColorbar {
  label: string
  unit: string
  min: number
  max: number
  gradient: string
}

/** Entries beyond this many render as a single muted, non-interactive "+N more" row instead of another swatch button. */
const LEGEND_CAP = 12

/** Stroke padding around the reference cell, so a 1px circle stroke never clips. */
const PAD = 1
/** Gap between the reference cell and its labels, and between leader line and text. */
const LABEL_GAP = 6
/** Headroom above the cell for the largest circle's label, half the label font plus slack. */
const TOP_PAD = 6

/** An SVG path for the upper half of a circle of radius `r` centred at `(cx, cy)`, left point to right point through the top - the split glyph's positive (upper) half. */
function upperSemicirclePath(cx: number, cy: number, r: number): string {
  return `M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}`
}

/** Both reference circles bottom-aligned on one baseline, each labelled through a leader line from its top. */
function CircleReferences({
  circles,
  split,
  unit,
  maxRadiusPx,
}: {
  circles: { value: number; radiusPx: number }[]
  split: boolean
  unit: string
  maxRadiusPx: number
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
              <path d={upperSemicirclePath(cx, baseline, c.radiusPx)} className="fill-none stroke-foreground/50" />
            ) : (
              <circle cx={cx} cy={baseline - c.radiusPx} r={c.radiusPx} className="fill-none stroke-foreground/50" />
            )}
            <line x1={cx} y1={top} x2={labelX - 3} y2={top} className="stroke-foreground/30" />
            <text x={labelX} y={top} dominantBaseline="central" className="fill-current text-2xs">
              {formatValue(c.value, unit)}
            </text>
          </g>
        )
      })}
    </svg>
  )
}

/** A compact by-value color-scale row: label above a gradient bar, min/max beneath its ends. */
function Colorbar({ bar }: { bar: LegendColorbar }) {
  return (
    <div className="flex flex-col gap-0.5">
      <div className="flex items-baseline gap-1 text-2xs text-muted-foreground">
        <span>{bar.label}</span>
        <span>{bar.unit}</span>
      </div>
      <div
        data-slot="colorbar-gradient"
        className="h-2 w-full rounded-full border border-border"
        style={{ background: bar.gradient }}
      />
      <div className="flex justify-between text-2xs text-muted-foreground">
        <span>{formatValue(bar.min, bar.unit)}</span>
        <span>{formatValue(bar.max, bar.unit)}</span>
      </div>
    </div>
  )
}

export function MapLegend(props: {
  title: string
  unit: string
  lineUnit?: string
  entries: LegendEntry[]
  onToggle: (carrier: string) => void
  references: LegendReferences
  split: boolean
  /** The reserved reference-cell radius, the largest the map can draw, independent of the current ladder values. */
  maxRadiusPx: number
  colorbars: LegendColorbar[]
}) {
  const { title, unit, lineUnit, entries, onToggle, references, split, maxRadiusPx, colorbars } = props
  if (entries.length === 0 && references.circles.length === 0 && !references.line && colorbars.length === 0)
    return null

  const visibleEntries = entries.slice(0, LEGEND_CAP)
  const overflow = entries.length - visibleEntries.length

  return (
    <div className="absolute bottom-4 left-4 flex max-h-[50%] w-48 flex-col gap-1.5 rounded-lg border border-border bg-popover p-2.5 text-popover-foreground shadow-sm ring-1 ring-foreground/10">
      <div className="shrink-0">
        <div className="text-xs font-medium">{title}</div>
        <div className="text-2xs text-muted-foreground">{unit}</div>
      </div>

      <div className="flex min-h-0 flex-col overflow-y-auto">
        {visibleEntries.map((entry) => (
          <button
            key={entry.carrier}
            type="button"
            onClick={() => onToggle(entry.carrier)}
            className={cn(
              "flex shrink-0 items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-xs hover:bg-muted",
              entry.hidden && "opacity-40",
            )}
          >
            <CarrierSwatch color={entry.color} />
            {entry.name}
          </button>
        ))}
        {overflow > 0 && <div className="shrink-0 px-1 py-0.5 text-xs text-muted-foreground">+{overflow} more</div>}
      </div>

      {(references.circles.length > 0 || references.line || colorbars.length > 0) && (
        <div className="flex shrink-0 flex-col gap-1 border-t border-border pt-1.5">
          {colorbars.map((bar) => (
            <Colorbar key={bar.label} bar={bar} />
          ))}
          {references.circles.length > 0 && (
            <CircleReferences circles={references.circles} split={split} unit={unit} maxRadiusPx={maxRadiusPx} />
          )}
          {references.line && (
            <div className="flex items-center gap-2 text-2xs text-muted-foreground">
              <svg data-slot="line-reference" width={28} height={12} className="shrink-0">
                <line
                  x1={0}
                  y1={6}
                  x2={28}
                  y2={6}
                  strokeWidth={references.line.widthPx}
                  className="stroke-foreground/50"
                />
              </svg>
              {formatValue(references.line.value, lineUnit ?? unit)}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
