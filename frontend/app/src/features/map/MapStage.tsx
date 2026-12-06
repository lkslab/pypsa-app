/** The map stage shared by the Map tab and the Open on map dialog. */
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react"
import {
  MapCanvas,
  type MapCanvasHandle,
  type Bounds,
  type SceneGroup,
  type SceneHover,
  type MapCanvasProps,
  type Viewport,
} from "@/components/map"
import { useVersion } from "@/lib/api/queries"
import { LayersHover } from "./LayersHover"
import { LayersPalette } from "./LayersPalette"
import type { ResolvedLayer } from "./layers/resolve"
import { routeHover } from "./layers/resolve"
import type { HoverBlock, LayerRow } from "./model"

/** Tailwind `@3xl` container breakpoint, below which the panel collapses to an overlay. */
const NARROW_PX = 768

const noop = () => {}

/** True while the element is narrower than the `@3xl` breakpoint. */
function useNarrow(ref: { current: HTMLElement | null }) {
  const [narrow, setNarrow] = useState(false)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setNarrow(el.clientWidth > 0 && el.clientWidth < NARROW_PX)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [ref])
  return narrow
}

/** Fills its nearest positioned ancestor. */
export function MapStage({
  rows,
  layers,
  groups,
  bounds,
  viewport,
  onViewport,
  onPick = noop,
  panel,
  onPanel,
  renderPanel,
  empty,
}: {
  rows: LayerRow[]
  /** The resolved layers behind `rows`, for routing hover. */
  layers: ResolvedLayer[]
  groups: SceneGroup[]
  /** The union of the visible layers' bounds, what Fit and the first view cover. */
  bounds: Bounds | null
  viewport: Viewport | null
  onViewport(viewport: Viewport): void
  onPick?: MapCanvasProps["onPick"]
  /** Whether the panel is open on a wide frame, a narrow frame keeps its own sheet state. */
  panel: boolean
  onPanel(open: boolean): void
  /** The panel to show, given the callback that closes it. */
  renderPanel(close: () => void): ReactNode
  /** Shown instead of the overlay when `rows` is empty. */
  empty?: ReactNode
}) {
  const { data: version } = useVersion({ throwOnError: false })
  const [hover, setHover] = useState<SceneHover | null>(null)
  const handle = useRef<MapCanvasHandle>(null)
  const frame = useRef<HTMLDivElement>(null)
  const narrow = useNarrow(frame)
  const [sheet, setSheet] = useState(false)
  const shown = narrow ? sheet : panel
  const setShown = narrow ? setSheet : onPanel
  const styleUrls = useMemo(
    () => ({
      light: version?.map_style_url || null,
      dark: version?.map_style_url_dark || null,
    }),
    [version?.map_style_url, version?.map_style_url_dark],
  )
  const blocks: HoverBlock[] = hover
    ? routeHover(layers, hover.picks).flatMap(({ id, hover: h }) => {
        const row = rows.find((r) => r.entryId === id)
        if (!row) throw new Error(`hover routed to unknown layer ${id}`)
        return [{ entryId: id, title: row.title, file: row.file, hover: h }]
      })
    : []

  return (
    <div ref={frame} className="isolate absolute inset-0 overflow-hidden">
      <MapCanvas
        interleaved
        mode="pan"
        viewport={viewport}
        fitBounds={bounds}
        groups={groups}
        styleUrls={styleUrls}
        onPick={onPick}
        onLasso={noop}
        onViewport={onViewport}
        onHover={setHover}
        handleRef={handle}
      >
        {rows.length === 0 ? (
          empty
        ) : (
          <div className="@container pointer-events-none absolute inset-0 z-raised">
            <div className="absolute inset-y-2 right-2 z-sticky flex flex-col items-end gap-2">
              {shown && renderPanel(() => setShown(false))}
            </div>
            {hover && (
              <LayersHover
                blocks={blocks}
                x={hover.x}
                y={hover.y}
                frame={{
                  width: frame.current?.clientWidth ?? 0,
                  height: frame.current?.clientHeight ?? 0,
                }}
              />
            )}
            <div className="pointer-events-auto">
              <LayersPalette
                panel={shown}
                onShow={() => setShown(true)}
                onFit={() => handle.current?.fit()}
              />
            </div>
          </div>
        )}
      </MapCanvas>
    </div>
  )
}
