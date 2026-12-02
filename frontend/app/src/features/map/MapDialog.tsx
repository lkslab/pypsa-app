/** A map layer on the map: the figure's grid, geometry or capacity map over the shared basemap, in the pill's fullscreen frame. */
import { useMemo, useRef, useState } from "react"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { useIsDark } from "@/lib/theme"
import type { MapPayload } from "@/features/charts"
import { LayerPanel } from "./LayerPanel"
import { MapStage } from "./MapStage"
import type { LayerRow } from "./model"
import { mapLayer } from "./scene"

const noop = () => {}

function MapBody({ payload, title }: { payload: MapPayload; title: string }) {
  const isDark = useIsDark()
  const layer = useMemo(() => mapLayer(payload, isDark), [payload, isDark])
  const [opacity, setOpacity] = useState(layer.defaultOpacity)
  const [panel, setPanel] = useState(true)
  const file = "files" in payload.definition ? (payload.definition.files[0] ?? "") : ""
  const rows = useMemo<LayerRow[]>(
    () => [
      {
        entryId: "dialog",
        title,
        file,
        origin: payload.credit ?? "",
        hidden: false,
        opacity,
        legend: layer.legend,
        stateText: null,
        layer,
      },
    ],
    [title, file, payload.credit, opacity, layer],
  )

  return (
    <MapStage
      rows={rows}
      viewport={null}
      onViewport={noop}
      panel={panel}
      onPanel={setPanel}
      renderPanel={(close) => (
        <LayerPanel mode="static" rows={rows} onOpacity={(_, v) => setOpacity(v)} onClose={close} />
      )}
    />
  )
}

export default function MapDialog({
  open,
  onOpenChange,
  payload,
  title,
}: {
  open: boolean
  onOpenChange(open: boolean): void
  payload: MapPayload
  title: string
}) {
  // The popup takes initial focus, since a button would open its tooltip and eat the first Escape.
  const popup = useRef<HTMLDivElement>(null)
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent ref={popup} size="full" className="h-viewport-85" initialFocus={popup}>
        <DialogHeader>
          <DialogTitle className="pr-8">{title}</DialogTitle>
        </DialogHeader>
        <div className="relative min-h-0 flex-1 overflow-hidden rounded-md">
          {open && <MapBody payload={payload} title={title} />}
        </div>
      </DialogContent>
    </Dialog>
  )
}
