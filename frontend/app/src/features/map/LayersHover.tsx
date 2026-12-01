import { HoverShell } from "@/components/map"
import { HoverBody } from "./HoverBody"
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
  return (
    <HoverShell x={x} y={y} frame={frame} className="flex max-w-64 flex-col gap-2">
      {blocks.map((b) => (
        <div key={b.entryId} className="flex flex-col gap-0.5">
          <div className="flex items-baseline gap-1.5 text-2xs text-muted-foreground">
            <span className="truncate">{b.title}</span>
            {b.file && <span className="truncate font-mono">{b.file}</span>}
          </div>
          <HoverBody hover={b.hover} />
        </div>
      ))}
    </HoverShell>
  )
}
