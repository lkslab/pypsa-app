/** An input layer on the map: the figure's grid or geometry over the shared basemap, in the pill's fullscreen frame. */
import { useMemo, useRef, useState } from "react"
import { MapCanvas, type MapCanvasHandle, type SceneHover } from "@/components/map"
import { Badge } from "@/components/ui/badge"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { useVersion } from "@/lib/api/queries"
import { useIsDark } from "@/lib/theme"
import { chartStyle } from "../style"
import { HoverCard } from "./HoverCard"
import { LegendCard } from "./LegendCard"
import { MapPalette } from "./MapPalette"
import { inputLayer, withOpacity, type InputPayload } from "./scene"

const noop = () => {}

function MapBody({ payload }: { payload: InputPayload }) {
  const isDark = useIsDark()
  const { data: version } = useVersion({ throwOnError: false })
  const layer = useMemo(() => inputLayer(payload, chartStyle(payload, isDark)), [payload, isDark])
  const [opacity, setOpacity] = useState(layer.defaultOpacity)
  const [hover, setHover] = useState<SceneHover | null>(null)
  const handle = useRef<MapCanvasHandle>(null)
  const frame = useRef<HTMLDivElement>(null)
  const styleUrls = useMemo(
    () => ({ light: version?.map_style_url || null, dark: version?.map_style_url_dark || null }),
    [version?.map_style_url, version?.map_style_url_dark],
  )
  const scene = useMemo(() => withOpacity(layer.scene, opacity), [layer, opacity])
  const card = hover ? layer.hover(hover.pick) : null

  return (
    <div ref={frame} className="relative h-full w-full overflow-hidden rounded-md">
      <MapCanvas
        interleaved
        mode="pan"
        viewport={null}
        fitBounds={layer.bounds}
        scene={scene}
        styleUrls={styleUrls}
        onPick={noop}
        onLasso={noop}
        onViewport={noop}
        onHover={setHover}
        handleRef={handle}
      >
        <div className="pointer-events-none absolute inset-0 z-10">
          <div className="pointer-events-auto">
            <LegendCard legend={layer.legend} />
          </div>
          {hover && card && (
            <HoverCard
              hover={card}
              x={hover.x}
              y={hover.y}
              frame={{
                width: frame.current?.clientWidth ?? 0,
                height: frame.current?.clientHeight ?? 0,
              }}
            />
          )}
          <div className="pointer-events-auto">
            <MapPalette
              opacity={opacity}
              onOpacity={setOpacity}
              onFit={() => handle.current?.fit()}
            />
          </div>
        </div>
      </MapCanvas>
    </div>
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
  payload: InputPayload
  title: string
}) {
  const file = "files" in payload.definition ? payload.definition.files[0] : undefined
  // The popup takes initial focus, since a button would open its tooltip and eat the first Escape.
  const popup = useRef<HTMLDivElement>(null)
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent ref={popup} size="full" className="h-viewport-85" initialFocus={popup}>
        <DialogHeader>
          <div className="flex flex-wrap items-center gap-2 pr-8">
            <DialogTitle>{title}</DialogTitle>
            {file && (
              <Badge variant="secondary">
                <span className="font-mono">{file}</span>
              </Badge>
            )}
            {payload.credit && (
              <span className="text-xs text-muted-foreground">{payload.credit}</span>
            )}
          </div>
        </DialogHeader>
        <div className="min-h-0 flex-1">{open && <MapBody payload={payload} />}</div>
      </DialogContent>
    </Dialog>
  )
}
