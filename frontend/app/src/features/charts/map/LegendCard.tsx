/** The layer's legend, top-left over the map: name, unit, a ramp, bands or categories, and the hint. */
import type { CSSProperties } from "react"
import type { LayerLegend, LegendItem } from "./scene"

function Swatches({ items }: { items: LegendItem[] }) {
  return (
    <ul className="flex min-h-0 flex-col gap-0.5 overflow-y-auto">
      {items.map((item) => (
        <li key={item.label} className="flex items-center gap-1.5 text-xs">
          <span
            data-swatch
            className="size-2.5 shrink-0 rounded-sm bg-(--swatch)"
            style={{ "--swatch": item.color } as CSSProperties}
          />
          <span className="truncate">{item.label}</span>
        </li>
      ))}
    </ul>
  )
}

/** The legend's name, unit, ramp, bands or categories, and hint, without a card around it. */
export function LegendBody({ legend }: { legend: LayerLegend }) {
  const { name, unit, scale, hint } = legend
  return (
    <>
      <div className="shrink-0">
        <div className="text-xs font-medium">{name}</div>
        {unit && <div className="text-2xs text-muted-foreground">{unit}</div>}
      </div>
      {scale?.kind === "ramp" && (
        <div className="flex flex-col gap-0.5">
          <div
            className="h-2 rounded-sm bg-(image:--ramp)"
            style={{ "--ramp": scale.gradient } as CSSProperties}
          />
          <div className="flex justify-between text-2xs text-muted-foreground">
            <span>{scale.low}</span>
            <span>{scale.high}</span>
          </div>
        </div>
      )}
      {scale?.kind === "bands" && <Swatches items={scale.pieces} />}
      {scale?.kind === "categories" && <Swatches items={scale.items} />}
      {hint && <div className="shrink-0 text-2xs text-muted-foreground">{hint}</div>}
    </>
  )
}

export function LegendCard({ legend }: { legend: LayerLegend }) {
  return (
    <div
      data-testid="map-legend"
      className="absolute top-2 left-2 flex max-h-50p w-48 flex-col gap-1.5 rounded-lg border border-border bg-popover p-2.5 text-popover-foreground shadow-sm ring-1 ring-foreground/10"
    >
      <LegendBody legend={legend} />
    </div>
  )
}
