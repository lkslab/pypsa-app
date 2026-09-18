/**
 * The map lens' legend: carrier swatches with visibility toggles, plus the
 * area-true size references for the current bus and branch metrics. Plain
 * data props, no state, no harness needed.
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

/** An SVG path for the upper half of a circle of radius `r` centred at `(cx, cy)`, left point to right point through the top - the split glyph's positive (upper) half. */
function upperSemicirclePath(cx: number, cy: number, r: number): string {
  return `M ${cx - r} ${cy} A ${r} ${r} 0 0 1 ${cx + r} ${cy}`
}

export function MapLegend(props: {
  title: string
  unit: string
  lineUnit?: string
  entries: LegendEntry[]
  onToggle: (carrier: string) => void
  references: LegendReferences
  split: boolean
}) {
  const { title, unit, lineUnit, entries, onToggle, references, split } = props
  if (entries.length === 0) return null

  const size = Math.max(4, ...references.circles.map((c) => c.radiusPx * 2), references.line?.widthPx ?? 0)

  return (
    <div className="absolute bottom-4 left-4 flex w-48 flex-col gap-2 rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-sm ring-1 ring-foreground/10">
      <div>
        <div className="text-sm font-medium">{title}</div>
        <div className="text-xs text-muted-foreground">{unit}</div>
      </div>

      <div className="flex flex-col">
        {entries.map((entry) => (
          <button
            key={entry.carrier}
            type="button"
            onClick={() => onToggle(entry.carrier)}
            className={cn(
              "flex items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-xs hover:bg-muted",
              entry.hidden && "opacity-40",
            )}
          >
            <CarrierSwatch color={entry.color} />
            {entry.name}
          </button>
        ))}
      </div>

      {(references.circles.length > 0 || references.line) && (
        <div className="flex flex-col gap-1.5 border-t border-border pt-2">
          {references.circles.map((c) => (
            <div key={c.value} className="flex items-center gap-2 text-xs text-muted-foreground">
              <svg width={size} height={size} className="shrink-0">
                {split ? (
                  <path
                    d={upperSemicirclePath(size / 2, size / 2, c.radiusPx)}
                    className="fill-none stroke-foreground/50"
                  />
                ) : (
                  <circle cx={size / 2} cy={size / 2} r={c.radiusPx} className="fill-none stroke-foreground/50" />
                )}
              </svg>
              {formatValue(c.value, unit)}
            </div>
          ))}
          {references.line && (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <svg width={size} height={size} className="shrink-0">
                <line
                  x1={0}
                  y1={size / 2}
                  x2={size}
                  y2={size / 2}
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
