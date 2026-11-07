/** The legend card: carrier swatches with visibility toggles, then the ladder references and colorbars. */
import { CarrierSwatch } from "@/components/ComponentValue"
import { ColormapBar, LadderLegend } from "@/components/map"
import { cn } from "@/lib/utils"
import { formatValue } from "../glyphs/format"
import type { Legend } from "./legend"

/** Entries beyond this many render as a single muted, non-interactive "+N more" row instead of another swatch button. */
const LEGEND_CAP = 12

export function MapLegend(props: { legend: Legend; onToggle(carrier: string): void }) {
  const { legend, onToggle } = props
  const { title, busUnit, branchUnit, entries, references, colorbars, split, maxRadiusPx } = legend
  if (!legend.hasContent) return null

  const visibleEntries = entries.slice(0, LEGEND_CAP)
  const overflow = entries.length - visibleEntries.length
  const hasReferences =
    references.circles.length > 0 || references.line !== null || colorbars.length > 0

  return (
    <div className="absolute top-2 left-2 flex max-h-50p w-48 flex-col gap-1.5 rounded-lg border border-border bg-popover p-2.5 text-popover-foreground shadow-sm ring-1 ring-foreground/10">
      <div className="shrink-0">
        <div className="text-xs font-medium">{title}</div>
        <div className="text-2xs text-muted-foreground">{busUnit}</div>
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
        {overflow > 0 && (
          <div className="shrink-0 px-1 py-0.5 text-xs text-muted-foreground">+{overflow} more</div>
        )}
      </div>

      {hasReferences && (
        <div className="flex shrink-0 flex-col gap-1 border-t border-border pt-1.5">
          {colorbars.map((bar, i) => (
            <ColormapBar key={i} {...bar} format={formatValue} />
          ))}
          <LadderLegend
            circles={references.circles}
            line={references.line}
            split={split}
            unit={busUnit}
            lineUnit={branchUnit}
            maxRadiusPx={maxRadiusPx}
            format={formatValue}
          />
        </div>
      )}
    </div>
  )
}
