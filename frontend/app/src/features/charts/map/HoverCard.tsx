/** The card at the cursor: a cell's place and value, or a feature's name, category and value. */
import type { CSSProperties } from "react"
import { cn } from "@/lib/utils"
import type { HoverValue, LayerHover, LegendItem } from "./scene"

function Quantity({ value }: { value: HoverValue }) {
  return (
    <>
      {value.number && <b className="font-semibold">{value.number}</b>}
      {value.unit && ` ${value.unit}`}
    </>
  )
}

function Category({ item }: { item: LegendItem }) {
  return (
    <div className="flex items-center gap-1.5">
      <span
        data-swatch
        className="size-2.5 shrink-0 rounded-sm bg-(--swatch)"
        style={{ "--swatch": item.color } as CSSProperties}
      />
      {item.label}
    </div>
  )
}

/** A pick's text: the name, then a cell's place or a feature's category, and the value. */
export function HoverBody({ hover }: { hover: LayerHover }) {
  return (
    <>
      <div className="font-medium">{hover.name}</div>
      {hover.kind === "cell" && (
        <>
          <div className="text-muted-foreground">{hover.where}</div>
          {hover.category && <Category item={hover.category} />}
          {hover.value && (
            <div>
              <Quantity value={hover.value} />
            </div>
          )}
        </>
      )}
      {hover.kind === "feature" && (
        <>
          {hover.category && <Category item={hover.category} />}
          {hover.value && (
            <div>
              <Quantity value={hover.value} />
            </div>
          )}
        </>
      )}
    </>
  )
}

export function HoverCard({
  hover,
  x,
  y,
  frame,
}: {
  hover: LayerHover
  x: number
  y: number
  /** The map's size, so the card flips to stay inside it. */
  frame: { width: number; height: number }
}) {
  const left = frame.width > 0 && x > frame.width / 2
  const top = frame.height > 0 && y > frame.height / 2
  return (
    <div
      data-testid="map-hover"
      className={cn(
        "pointer-events-none absolute top-(--y) left-(--x) z-20 flex max-w-60 flex-col gap-0.5 rounded-lg border border-border bg-popover px-2.5 py-1.5 text-xs text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        left ? "-ml-3 -translate-x-full" : "ml-3",
        top ? "-mt-3 -translate-y-full" : "mt-3",
      )}
      style={{ "--x": `${x}px`, "--y": `${y}px` } as CSSProperties}
    >
      <HoverBody hover={hover} />
    </div>
  )
}
