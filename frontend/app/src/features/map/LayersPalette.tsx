/** The bottom-centre pill: fit to the layers, the panel opener (only while the panel is closed) and the basemap. */
import { ListTree, Maximize } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { BasemapMenu, PaletteShell } from "@/components/map"

export function LayersPalette({
  panel,
  onShow,
  onFit,
}: {
  panel: boolean
  onShow(): void
  onFit(): void
}) {
  return (
    <PaletteShell>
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
      <BasemapMenu />
    </PaletteShell>
  )
}
