import type { CSSProperties } from "react"
import { HoverBody } from "@/features/charts"
import { cn } from "@/lib/utils"
import type { HoverBlock } from "./model"

/** The card at the cursor: one block per layer under it, each headed by its title and file. */
export function LayersHover({
  blocks,
  x,
  y,
  frame,
}: {
  blocks: HoverBlock[]
  x: number
  y: number
  /** The map's size, so the card flips to stay inside it. */
  frame: { width: number; height: number }
}) {
  if (blocks.length === 0) return null
  const left = frame.width > 0 && x > frame.width / 2
  const top = frame.height > 0 && y > frame.height / 2
  return (
    <div
      data-testid="map-hover"
      className={cn(
        "pointer-events-none absolute top-(--y) left-(--x) z-20 flex max-w-64 flex-col gap-2 rounded-lg border border-border bg-popover px-2.5 py-1.5 text-xs text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        left ? "-ml-3 -translate-x-full" : "ml-3",
        top ? "-mt-3 -translate-y-full" : "mt-3",
      )}
      style={{ "--x": `${x}px`, "--y": `${y}px` } as CSSProperties}
    >
      {blocks.map((b) => (
        <div key={b.entryId} className="flex flex-col gap-0.5">
          <div className="flex items-baseline gap-1.5 text-2xs text-muted-foreground">
            <span className="truncate">{b.title}</span>
            {b.file && <span className="truncate font-mono">{b.file}</span>}
          </div>
          <HoverBody hover={b.hover} />
        </div>
      ))}
    </div>
  )
}
