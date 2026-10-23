/**
 * The map lens, one maplibre-gl basemap with a deck.gl overlay drawing bus
 * pies and branch edges for one carrier. This file is composition only: it
 * wires `useMapEncoding`, `useMapTime`, `useMapTables`, `useBasemapStyle`,
 * `useMaplibre`, `useMapSelection`, `useMapLayers` and `useOverlayProps`
 * together and renders their output. The imperative maplibre-gl/deck.gl
 * lifecycle lives in `use-maplibre.ts`, interaction state (click, lasso,
 * search, hover, inspector) in `use-map-selection.ts`, and everything drawn
 * from geo and the channel tables (glyphs, deck.gl layers, the legend) in
 * `use-map-layers.ts`. Those hooks' own pure callees (selection, geometry,
 * model, glyphs, layers) stay unit tested even though this file isn't.
 */
import { useCallback, useRef } from "react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { errorMessage } from "@/lib/api/client"
import { useMapGeo, useMapMetrics, useMapSources, useVersion } from "@/lib/api/queries"
import { useCarrierColors } from "@/lib/registry/carriers"
import { useIsDark } from "@/stores/theme"
import { useSetTabState, useTabField, useTabState } from "@/stores/tab-context"
import { branchKeys, type BranchKey } from "./layers"
import { MapHoverCard } from "./hover"
import { MapInspector } from "./inspector"
import { MapLegend } from "./legend"
import { MAX_RADIUS_PX } from "./glyphs"
import type { BusGlyph } from "./model"
import { MapPalette, type Basemap } from "./palette"
import type { MapMode } from "./selection"
import { TimeStrip } from "./time-strip"
import { MapToolbar } from "./toolbar"
import { useBasemapStyle } from "./use-basemap"
import { useMapEncoding } from "./use-map-encoding"
import { useMaplibre, useOverlayProps } from "./use-maplibre"
import { useMapLayers } from "./use-map-layers"
import { useMapSelection } from "./use-map-selection"
import { useMapTables } from "./use-map-tables"
import { useMapTime } from "./use-map-time"

export default function MapView({ projectId, path }: { projectId: string; path: string }) {
  const [carrier, setCarrier] = useTabField("carrier", "")
  // Shape matches MapTabState (declared once in use-map-selection.ts).
  const [mapState, setMapState] = useTabState("map", {
    selection: [] as string[],
    mode: "pan" as MapMode,
    hidden: [] as BranchKey[],
    // "" means unset, the default tracks the app theme until the user picks
    // one explicitly, at which point the real choice is persisted here.
    basemap: "" as Basemap | "",
    branch: "",
    hiddenCarriers: [] as string[],
    geometry: false,
  })
  const setTabState = useSetTabState()
  const { data: version } = useVersion()
  const { data: geo, isLoading, error } = useMapGeo(projectId, path, carrier)
  const { data: metrics, error: metricsError } = useMapMetrics(projectId, path, carrier)
  const { data: sources, error: sourcesError } = useMapSources(projectId, path)
  const { colorFor, nameFor } = useCarrierColors(projectId, path)
  const isDark = useIsDark()

  const encoding = useMapEncoding(sources)
  const {
    resolutions,
    pie,
    split,
    scale,
    splitActive,
    busColormap,
    branchColormap,
    timeVarying,
    framesEnabled,
    onChannel,
    flowAvailable,
    flowOn,
    onFlow,
    onPie,
    onSplit,
    onScale,
    onBusColormap,
    onBranchColormap,
  } = encoding

  const { axis, live, setLive, onCommit, request, current, error: timeError } = useMapTime(projectId, path, timeVarying)

  const tables = useMapTables({
    projectId,
    path,
    carrier,
    geo,
    metrics,
    encoding: { resolutions, framesEnabled },
    time: { request, current, axis },
  })

  const noCoords = !!geo && geo.carriers.length > 0 && geo.locations.name.length === 0
  const hasGeometry = !!geo && geo.edges.geometry.some((g) => g !== null)

  const basemap: Basemap = mapState.basemap || (isDark ? "dark" : "light")
  const setBasemap = useCallback((b: Basemap) => setMapState({ basemap: b }), [setMapState])
  const style = useBasemapStyle(basemap, isDark, version)

  /** The map + lasso surface, made focusable so Escape can be scoped to it. */
  const surfaceRef = useRef<HTMLDivElement>(null)
  const mode = mapState.mode
  const map = useMaplibre({ version, style, mode, geo })

  // layers.glyphs is only known once useMapLayers runs, after this hook, so
  // onMapClick (inside useMapSelection) resolves a pick off this shared ref,
  // written below but current by click time.
  const glyphsRef = useRef<BusGlyph[]>([])
  const selection = useMapSelection({ mapState, setMapState, setTabState, geo, glyphsRef, map })

  const layers = useMapLayers({
    geo,
    tables,
    encoding,
    selection,
    mode,
    pathGeometry: mapState.geometry,
    zoom: map.zoom,
    viewBounds: map.viewBounds,
    mapGeneration: map.mapGeneration,
    isDark,
    colorFor,
    nameFor,
  })
  glyphsRef.current = layers.glyphs

  useOverlayProps(map, layers.layers, selection.onMapHover, selection.onMapClick)

  const { busUnit, branchUnit, flowUnit } = layers.legend

  const focusSurface = () => surfaceRef.current?.focus()

  const firstError = error ?? metricsError ?? sourcesError ?? timeError ?? tables.error

  return (
    <div className="flex h-full w-full flex-col overflow-hidden">
      <MapToolbar
        carriers={geo?.carriers ?? []}
        carrier={carrier || geo?.carrier || ""}
        onCarrier={setCarrier}
        sources={sources}
        resolutions={resolutions}
        onChannel={onChannel}
        flowAvailable={flowAvailable}
        flowOn={flowOn}
        onFlow={onFlow}
        pie={pie}
        onPie={onPie}
        split={split}
        onSplit={onSplit}
        scale={scale}
        onScale={onScale}
        busColormap={busColormap}
        onBusColormap={onBusColormap}
        branchColormap={branchColormap}
        onBranchColormap={onBranchColormap}
        selectionCount={selection.selectionCount}
        onClearSelection={selection.clearSelection}
      />
      <div className="relative min-h-0 flex-1 overflow-hidden">
        <div
          ref={surfaceRef}
          tabIndex={-1}
          className="absolute inset-0 outline-none"
          onPointerDown={focusSurface}
          onKeyDown={selection.onSurfaceKeyDown}
        >
          {/* maplibre's stylesheet forces position relative on its container,
              which beats the absolute class, so size it explicitly. */}
          <div ref={map.containerRef} className="h-full w-full" />

          {map.failure && (
            <div className="absolute inset-0 z-overlay flex items-center justify-center bg-background p-6">
              <Alert variant="destructive" className="max-w-md">
                <AlertDescription className="flex flex-col items-start gap-3">
                  <span>{map.failure}</span>
                  <Button variant="outline" size="sm" onClick={() => setTabState({ section: "tables" })}>
                    Show tables
                  </Button>
                </AlertDescription>
              </Alert>
            </div>
          )}

          {mode === "lasso" && (
            <svg
              className="absolute inset-0 h-full w-full cursor-crosshair touch-none"
              onPointerDown={selection.lasso.onDown}
              onPointerMove={selection.lasso.onMove}
              onPointerUp={selection.lasso.onUp}
              onPointerCancel={selection.lasso.onCancel}
            >
              {selection.lasso.points.length > 1 && (
                <polyline
                  points={selection.lasso.points.map(([x, y]) => `${x},${y}`).join(" ")}
                  className="fill-primary/15 stroke-primary"
                  strokeWidth={1.5}
                />
              )}
            </svg>
          )}
        </div>

        {noCoords && (
          <div className="absolute inset-0 z-overlay flex items-center justify-center bg-background text-sm text-muted-foreground">
            No buses with usable coordinates
          </div>
        )}

        {isLoading && (
          <div className="absolute inset-0 flex items-center justify-center bg-background/40">
            <Spinner delay={0} />
          </div>
        )}

        <div className="@container pointer-events-none absolute inset-0 z-10">
          {/* The column's inset caps the inspector card's height, so a long
              selection scrolls inside the card instead of growing past the map. */}
          <div className="absolute inset-y-2 right-2 flex flex-col items-end gap-2">
            {(firstError || (geo && geo.dropped > 0)) && (
              <div className="pointer-events-auto max-w-xs shrink-0">
                <Alert
                  variant={firstError ? "destructive" : "default"}
                  className="bg-popover shadow-sm ring-1 ring-foreground/10"
                >
                  <AlertDescription>
                    {firstError ? errorMessage(firstError) : `${geo!.dropped} buses without coordinates are not on the map`}
                  </AlertDescription>
                </Alert>
              </div>
            )}

            {geo && selection.inspectorTarget && (
              <MapInspector
                target={selection.inspectorTarget}
                geo={geo}
                metrics={metrics}
                busTable={tables.busTable}
                flowVals={layers.flowVals}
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
                mode={mode}
                onMode={(m) => setMapState({ mode: m })}
                onFit={map.fit}
                search={selection.search}
                layers={{
                  keys: branchKeys(geo),
                  hidden: selection.hidden,
                  onToggle: selection.toggleHiddenLayer,
                  hasGeometry,
                  geometry: mapState.geometry,
                  onGeometry: (v) => setMapState({ geometry: v }),
                  basemap,
                  onBasemap: setBasemap,
                }}
              />
            </div>
          )}

          {geo && layers.legend.hasContent && (
            <div className="pointer-events-auto">
              <MapLegend
                title={layers.legend.title}
                unit={busUnit}
                lineUnit={branchUnit}
                entries={layers.legend.entries}
                onToggle={selection.toggleHiddenCarrier}
                references={layers.legend.references}
                split={splitActive}
                maxRadiusPx={MAX_RADIUS_PX * layers.legend.scale}
                colorbars={layers.legend.colorbars}
              />
            </div>
          )}

          {selection.hover && geo && (
            <MapHoverCard
              ref={selection.hoverCardRef}
              target={selection.hover.target}
              geo={geo}
              busTable={tables.busTable}
              branchVals={layers.hoverBranchVals}
              flowVals={layers.flowVals}
              busUnit={busUnit}
              branchUnit={branchUnit}
              flowUnit={flowUnit}
              colorFor={colorFor}
              nameFor={nameFor}
              className="pointer-events-none"
              style={{ left: selection.cardOffset.left, top: selection.cardOffset.top }}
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
