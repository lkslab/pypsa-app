/**
 * The map's toolbar: the carrier picker, the Size/Width encoding chips,
 * the Flow toggle, the More editor, and the selection badge. Renders as the
 * map section's `Toolbar` row above MapView's canvas.
 */
import { X } from "lucide-react"
import { Toolbar } from "@/workspace"
import { Badge } from "@/components/ui/badge"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { MapGeoResponse, MapSourcesResponse } from "@/lib/api/types"
import { EncodingChips, MoreEditor } from "./editor"
import type { MapEncoding } from "./use-encoding"

function ToolbarField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <span>{label}</span>
      {children}
    </div>
  )
}

export function MapToolbar(props: {
  carriers: MapGeoResponse["carriers"]
  /** The resolved carrier: the tab's pick, else the one geo resolved. */
  carrier: string
  onCarrier: (c: string) => void
  selectionCount: number
  onClearSelection: () => void
  sources: MapSourcesResponse | undefined
  encoding: MapEncoding
}) {
  const { carriers, carrier, onCarrier, selectionCount, onClearSelection, sources, encoding } =
    props

  const carrierItems = carriers.map((c) => ({ value: c, label: c }))

  return (
    <Toolbar
      end={
        selectionCount > 0 && (
          <Badge variant="secondary" size="lg">
            {selectionCount} selected
            <button
              type="button"
              aria-label="Clear selection"
              onClick={onClearSelection}
              className="rounded-full p-0.5 hover:bg-foreground/10"
            >
              <X className="size-3" />
            </button>
          </Badge>
        )
      }
    >
      {carriers.length > 0 && (
        <ToolbarField label="Carrier">
          {carriers.length === 1 ? (
            <span className="text-foreground">{carriers[0]}</span>
          ) : (
            <Select value={carrier} onValueChange={(v) => v && onCarrier(v)} items={carrierItems}>
              <SelectTrigger className="w-40" size="sm">
                <SelectValue placeholder="Select carrier" />
              </SelectTrigger>
              <SelectContent>
                {carriers.map((c) => (
                  <SelectItem key={c} value={c}>
                    {c}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </ToolbarField>
      )}

      <div className="flex flex-wrap items-center gap-1.5">
        <EncodingChips
          sources={sources}
          resolutions={encoding.resolutions}
          onChannel={encoding.onChannel}
          flowAvailable={encoding.flowAvailable}
          flowOn={encoding.flowOn}
          onFlow={encoding.onFlow}
        />
        <MoreEditor sources={sources} {...encoding} />
      </div>
    </Toolbar>
  )
}
