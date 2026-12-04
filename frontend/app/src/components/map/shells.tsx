/** Slot-taking chrome for the map overlays: the bottom pill, its basemap menu, and the hover popover. */
import { Layers } from "lucide-react"
import type { CSSProperties, ReactNode } from "react"
import { IconButton } from "@/components/icon-button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { cn } from "@/lib/utils"
import { useBasemap } from "./basemap"
import { BasemapItems } from "./BasemapItems"

export function PaletteShell({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div
      className={cn(
        "absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10 @max-3xl:bottom-9",
        className,
      )}
    >
      {children}
    </div>
  )
}

export function BasemapMenu() {
  const basemap = useBasemap()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <IconButton
            label="Basemap"
            variant="ghost"
            size="icon-sm"
            shape="pill"
            className="max-md:size-11"
          />
        }
      >
        <Layers />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="center" side="top">
        <BasemapItems value={basemap.basemap} onChange={basemap.set} />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function HoverShell({
  x,
  y,
  frame,
  className,
  children,
}: {
  x: number
  y: number
  /** The map's size, so the popover flips to stay inside it. */
  frame: { width: number; height: number }
  className?: string
  children: ReactNode
}) {
  const left = frame.width > 0 && x > frame.width / 2
  const top = frame.height > 0 && y > frame.height / 2
  return (
    <div
      data-testid="map-hover"
      className={cn(
        "pointer-events-none absolute top-(--y) left-(--x) z-sticky rounded-lg border border-border bg-popover px-2.5 py-1.5 text-xs text-popover-foreground shadow-sm ring-1 ring-foreground/10",
        left ? "-ml-3 -translate-x-full" : "ml-3",
        top ? "-mt-3 -translate-y-full" : "mt-3",
        className,
      )}
      style={{ "--x": `${x}px`, "--y": `${y}px` } as CSSProperties}
    >
      {children}
    </div>
  )
}
