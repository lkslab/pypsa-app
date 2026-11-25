/** The bottom-centre pill: fit to the layers, the panel opener (only while the panel is closed) and the basemap. */
import { Layers, ListTree, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapItems, useBasemap } from "@/components/map"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"

export function LayersPalette({
  panel,
  onShow,
  onFit,
}: {
  panel: boolean
  onShow(): void
  onFit(): void
}) {
  const basemap = useBasemap()
  return (
    <div className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-0.5 rounded-full border border-border bg-popover p-1 text-popover-foreground shadow-sm ring-1 ring-foreground/10 @max-3xl:bottom-9">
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
      {!panel && (
        <IconButton
          label="Show layers"
          variant="ghost"
          size="icon-sm"
          shape="pill"
          className="max-md:size-11"
          onClick={onShow}
        >
          <ListTree />
        </IconButton>
      )}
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
    </div>
  )
}
