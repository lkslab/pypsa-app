/** A layer's legend: name, unit, a ramp, bands or categories, and the hint, without a card around it. */
import type { CSSProperties } from "react"
import type { LayerLegend, LegendItem } from "./layers/presentation"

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
