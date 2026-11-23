/** The dialog's bottom-centre pill: fit to the layer, and a Layers menu with opacity and the basemap. */
import { Layers, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapItems, useBasemap } from "@/components/map"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Slider } from "@/components/ui/slider"

export function MapPalette({
  opacity,
  onOpacity,
  onFit,
}: {
  opacity: number
  onOpacity: (opacity: number) => void
  onFit: () => void
}) {
  const basemap = useBasemap()
  return (
    <div className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10">
      <IconButton
        label="Fit"
        variant="ghost"
        size="icon-sm"
        shape="pill"
        className="max-md:size-11"
        onClick={onFit}
      >
        <Maximize />
      </IconButton>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <IconButton
              label="Layers"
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
          <div className="flex flex-col gap-1 px-1.5 py-1">
            <label htmlFor="map-opacity" className="text-xs text-muted-foreground">
              Opacity
            </label>
            <Slider
              id="map-opacity"
              aria-label="Opacity"
              min={0}
              max={1}
              step={0.05}
              value={opacity}
              onValueChange={(v) => onOpacity(Array.isArray(v) ? (v[0] ?? opacity) : v)}
            />
          </div>
          <DropdownMenuSeparator />
          <BasemapItems value={basemap.basemap} onChange={basemap.set} />
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
