/** The map section's composer: the stages in order, each reading only the earlier ones, drawn by the engine's `MapCanvas`. */
import { useMemo, useRef, useState } from "react"
import {
  boundsOf,
  MapCanvas,
  type Bounds,
  type LngLat,
  type MapCanvasHandle,
} from "@/components/map"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Spinner } from "@/components/ui/spinner"
import { useMapGeo, useMapSources, useVersion } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useIsDark } from "@/lib/theme"
import { useTabField } from "@/workspace"
import { useData } from "./data/use-data"
import { MapToolbar } from "./encoding/toolbar"
import { useEncoding } from "./encoding/use-encoding"
import { buildGlyphs } from "./glyphs/glyphs"
import { MapLegend } from "./layers/legend-card"
import { branchKeys } from "./layers/scene"
import { useLayers } from "./layers/use-layers"
import { MapPalette } from "./palette"
import { MapHoverCard } from "./selection/hover"
import { MapInspector } from "./selection/inspector"
import { branchKeyOf } from "./selection/selection"
import { useSelection } from "./selection/use-selection"
import { useVisibility } from "./selection/use-visibility"
import { TimeStrip } from "./time/TimeStrip"
import { useTime } from "./time/use-time"

export default function MapView({ projectId, path }: { projectId: string; path: string }) {
  const [carrier, setCarrier] = useTabField("carrier")
  const [geometry, setGeometry] = useTabField("geometry")
  const [viewport, setViewport] = useTabField("v")
  const { data: version } = useVersion({ throwOnError: false })
  const {
    data: geo,
    isLoading,
    error,
  } = useMapGeo(projectId, path, carrier, { throwOnError: false })
  const { data: sources, error: sourcesError } = useMapSources(projectId, path, carrier, {
    throwOnError: false,
  })
  const { colorFor, nameFor } = useCarrierColors(projectId, path)
  const isDark = useIsDark()
  const frameRef = useRef<HTMLDivElement>(null)

  const encoding = useEncoding(sources)
  const { resolutions, splitActive, grouped, timeVarying } = encoding

  const {
    axis,
    live,
    setLive,
    onCommit,
    request,
    current,
    error: timeError,
  } = useTime(projectId, path, timeVarying)

  const data = useData({
    projectId,
    path,
    carrier,
    geo,
    encoding: { resolutions },
    time: { request, current, axis },
  })

  const { hidden, hiddenCarriers, toggleHiddenLayer, toggleHiddenCarrier } = useVisibility()

  const glyphs = useMemo(
    () => (geo ? buildGlyphs(geo, data, { splitActive, grouped }, hiddenCarriers) : null),
    [geo, data, splitActive, grouped, hiddenCarriers],
  )

  const canvas = useRef<MapCanvasHandle>(null)
  const selection = useSelection({ geo, glyphs, canvas, viewport })

  // Visible bounds size the glyph ladder, they arrive with each camera report.
  const [viewBounds, setViewBounds] = useState<Bounds | null>(null)
  const layers = useLayers({
    geo: geo ?? null,
    glyphs,
    encoding,
    selection: selection.selection,
    selectedBranch: selection.selectedBranch && branchKeyOf(selection.selectedBranch),
    hidden,
    viewBounds,
    colorFor,
    geometry,
    theme: isDark ? "dark" : "light",
    nameFor,
    hiddenCarriers,
  })

  const fitBounds = useMemo(
    () => (geo ? boundsOf(geo.locations.x.map((x, i): LngLat => [x, geo.locations.y[i]])) : null),
    [geo],
  )
  const layerKeys = useMemo(() => (geo ? branchKeys(geo) : []), [geo])
  const noCoords = !!geo && geo.carriers.length > 0 && geo.locations.name.length === 0
  const hasGeometry = !!geo && geo.edges.geometry.some((g) => g !== null)
  const styleUrls = useMemo(
    () => ({
      light: version?.map_style_url || null,
      dark: version?.map_style_url_dark || null,
    }),
    [version?.map_style_url, version?.map_style_url_dark],
  )

  /** The map surface, made focusable so Escape can be scoped to it. */
  const surfaceRef = useRef<HTMLDivElement>(null)
  const focusSurface = () => surfaceRef.current?.focus()

  const { busUnit, branchUnit, branchLabel, branchColorLabel, branchColorUnit, flowUnit } =
    layers.legend
  const firstError = error ?? sourcesError ?? timeError ?? data.error

  return (
    <div className="isolate flex h-full w-full flex-col overflow-hidden">
      <MapToolbar
        carriers={geo?.carriers ?? []}
        carrier={carrier || geo?.carrier || ""}
        onCarrier={setCarrier}
        sources={sources}
        encoding={encoding}
        selectionCount={selection.selectionCount}
        onClearSelection={selection.clearSelection}
      />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <div
          ref={surfaceRef}
          tabIndex={-1}
          className="absolute inset-0 focus-visible:-outline-offset-2"
          onPointerDown={focusSurface}
          onKeyDown={selection.onSurfaceKeyDown}
        >
          <MapCanvas
            scene={layers.scene}
            viewport={viewport}
            fitBounds={fitBounds}
            styleUrls={styleUrls}
            mode={selection.mode}
            onPick={selection.onPick}
            onHover={selection.onHover}
            onLasso={selection.onLasso}
            onViewport={(next, bounds) => {
              setViewport(next)
              setViewBounds(bounds)
            }}
            handleRef={canvas}
          />
        </div>

        {noCoords && (
          <div className="absolute inset-0 z-raised flex items-center justify-center bg-background text-sm text-muted-foreground">
            No buses with usable coordinates
          </div>
        )}

        {isLoading && (
          <div className="absolute inset-0 flex items-center justify-center bg-background/40">
            <Spinner delay={0} />
          </div>
        )}

        <div ref={frameRef} className="@container pointer-events-none absolute inset-0 z-raised">
          {/* The inset caps the inspector card's height so a long selection scrolls inside it. */}
          <div className="absolute inset-y-2 right-2 flex flex-col items-end gap-2">
            {(firstError || (geo && geo.dropped > 0)) && (
              <div className="pointer-events-auto max-w-xs shrink-0">
                <Alert
                  variant={firstError ? "destructive" : "default"}
                  className="bg-popover shadow-sm ring-1 ring-foreground/10"
                >
                  <AlertDescription>
                    {firstError
                      ? firstError instanceof Error
                        ? firstError.message
                        : String(firstError)
                      : `${geo!.dropped} buses without coordinates are not on the map`}
                  </AlertDescription>
                </Alert>
              </div>
            )}

            {geo && glyphs && selection.inspectorTarget && (
              <MapInspector
                target={selection.inspectorTarget}
                geo={geo}
                busTable={data.busTable}
                branchVals={glyphs.branchValues}
                branchLabel={branchLabel}
                branchUnit={branchUnit}
                branchColorVals={glyphs.branchColorValues}
                branchColorLabel={branchColorLabel}
                branchColorUnit={branchColorUnit}
                flowVals={glyphs.flowValues}
                split={splitActive}
                busUnit={busUnit}
                flowUnit={flowUnit}
                colorFor={colorFor}
                nameFor={nameFor}
                onSelect={selection.onInspectorSelect}
                onClose={selection.clearSelection}
                onShowInTables={selection.onShowInTables}
              />
            )}
          </div>

          {geo && (
            <div className="pointer-events-auto">
              <MapPalette
                mode={selection.mode}
                onMode={selection.setMode}
                onFit={() => canvas.current?.fit()}
                search={selection.search}
                layers={{
                  keys: layerKeys,
                  hidden,
                  onToggle: toggleHiddenLayer,
                  hasGeometry,
                  geometry,
                  onGeometry: setGeometry,
                }}
              />
            </div>
          )}

          {geo && (
            <div className="pointer-events-auto">
              <MapLegend legend={layers.legend} onToggle={toggleHiddenCarrier} />
            </div>
          )}

          {selection.hover && geo && glyphs && (
            <MapHoverCard
              target={selection.hover.target}
              geo={geo}
              busTable={data.busTable}
              branchVals={glyphs.branchValues}
              flowVals={glyphs.flowValues}
              busUnit={busUnit}
              branchUnit={branchUnit}
              flowUnit={flowUnit}
              colorFor={colorFor}
              nameFor={nameFor}
              x={selection.hover.x}
              y={selection.hover.y}
              frame={{
                width: frameRef.current?.clientWidth ?? 0,
                height: frameRef.current?.clientHeight ?? 0,
              }}
            />
          )}
        </div>
      </div>

      {timeVarying && (
        <TimeStrip key={path} axis={axis} value={live} onChange={setLive} onCommit={onCommit} />
      )}
    </div>
  )
}
