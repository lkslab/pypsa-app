/**
 * The map lens' toolbar: the carrier picker, the Size/Width encoding chips,
 * the Flow toggle, the More editor, and the selection badge. Sits in the row
 * MapView reserves above the canvas.
 */
import { X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { MapGeoResponse } from "@/lib/api/client"
import { EncodingChips, MoreEditor, type EncodingProps } from "./editor"

function ToolbarField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <span>{label}</span>
      {children}
    </div>
  )
}

export function MapToolbar(
  props: {
    carriers: MapGeoResponse["carriers"]
    /** The resolved carrier: the tab's pick, else the one geo resolved. */
    carrier: string
    onCarrier: (c: string) => void
    selectionCount: number
    onClearSelection: () => void
  } & EncodingProps,
) {
  const { carriers, carrier, onCarrier, selectionCount, onClearSelection, ...encoding } = props

  const carrierItems = carriers.map((c) => ({ value: c, label: c }))

  return (
    <div className="flex shrink-0 flex-wrap items-center gap-2 border-b bg-background px-3 py-2">
      {carriers.length === 1 && (
        <ToolbarField label="Carrier">
          <span className="text-foreground">{carriers[0]}</span>
        </ToolbarField>
      )}
      {carriers.length > 1 && (
        <ToolbarField label="Carrier">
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
        </ToolbarField>
      )}

      <div className="flex items-center gap-1.5">
        <EncodingChips
          sources={encoding.sources}
          resolutions={encoding.resolutions}
          onChannel={encoding.onChannel}
          flowAvailable={encoding.flowAvailable}
          flowOn={encoding.flowOn}
          onFlow={encoding.onFlow}
        />
        <MoreEditor {...encoding} />
      </div>

      <div className="ml-auto flex items-center gap-2">
        {selectionCount > 0 && (
          <Badge variant="secondary" className="h-7 gap-1.5 rounded-full px-2.5 text-xs">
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
        )}
      </div>
    </div>
  )
}
