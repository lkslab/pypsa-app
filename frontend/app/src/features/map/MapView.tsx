import { useEffect, useMemo, useRef, useState } from "react"
import type { FeatureCollection, Geometry } from "geojson"
import * as maplibregl from "maplibre-gl"
import type { Map as MlMap, Popup } from "maplibre-gl"
import { setWorkerUrl } from "maplibre-gl"
import maplibreWorkerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url"
import "maplibre-gl/dist/maplibre-gl.css"

// maplibre v6 loads its renderer as a separate module worker; rolldown-vite does
// not emit that asset from maplibre's own URL reference, leaving a 404 and a black
// canvas. ?worker&url makes Vite bundle the worker (resolving its shared-chunk
// import) and hands us the emitted URL.
setWorkerUrl(maplibreWorkerUrl)
import { Layers, Loader2, MapPinOff } from "lucide-react"
import { Card } from "@/components/ui/card"
import { Checkbox } from "@/components/ui/checkbox"
import { CarrierSwatch } from "@/components/ComponentValue"
import { useNetwork } from "@/lib/api/queries"
import { formatNumber } from "@/lib/format"
import { useCarrierColors } from "@/lib/registry/carriers"
import { componentCounts, getComponentSpec } from "@/lib/registry/components"
import { useIsDark, useThemeStore } from "@/stores/theme"
import { useSelect, useSelection } from "@/stores/workspace"
import { basemapStyle } from "./basemap"
import { markerImage, markerImageId, parseMarkerImageId } from "./markers"
import { useNetworkGeodata, type FeatureProps, type GeodataResult } from "./geodata"

const SELECT_COLOR = "#d10a49"
const CLUSTER_THRESHOLD = 2000

// Design tokens are authored in oklch(), which MapLibre paint specs cannot parse.
// Reading canvas fillStyle back keeps oklch in modern browsers, so paint one pixel
// and read it back: getImageData always rasterizes to concrete rgba.
const colorCanvas = document.createElement("canvas")
colorCanvas.width = colorCanvas.height = 1
const colorCtx = colorCanvas.getContext("2d", { willReadFrequently: true })
function toConcreteColor(value: string): string {
  if (!colorCtx || !value) return value
  colorCtx.clearRect(0, 0, 1, 1)
  colorCtx.fillStyle = value
  colorCtx.fillRect(0, 0, 1, 1)
  const [r, g, b, a] = colorCtx.getImageData(0, 0, 1, 1).data
  return a === 255 ? `rgb(${r}, ${g}, ${b})` : `rgba(${r}, ${g}, ${b}, ${(a / 255).toFixed(3)})`
}

/** Resolved value of a CSS design token (map paint and canvas images need concrete colors). */
function cssVar(name: string): string {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return toConcreteColor(raw)
}

interface LayerToggles {
  Bus: boolean
  Line: boolean
  Link: boolean
  Transformer: boolean
  injectors: boolean
}

/** Inject resolved carrier colors + icon ids into feature properties. */
function colorize(geo: GeodataResult, colorFor: (c: string | null | undefined) => string) {
  const withColor = <G extends Geometry>(
    fc: FeatureCollection<G, FeatureProps>,
    icon: boolean,
  ): FeatureCollection<G, FeatureProps> => ({
    type: "FeatureCollection",
    features: fc.features.map((f) => {
      const color = colorFor(f.properties.carrier || undefined)
      return {
        ...f,
        properties: {
          ...f.properties,
          color,
          ...(icon ? { icon: markerImageId(f.properties.shape ?? "diamond", color) } : {}),
        },
      }
    }),
  })
  return {
    buses: withColor(geo.buses, false),
    edges: withColor(geo.edges, false),
    injectors: withColor(geo.injectors, true),
  }
}

/** Build popup content with safe DOM methods (feature props are untrusted data). */
function buildPopupContent(props: Record<string, unknown>): HTMLElement {
  const component = String(props.component)
  const spec = getComponentSpec(component)

  const el = document.createElement("div")
  el.className = "text-xs min-w-44"

  const title = document.createElement("div")
  title.className = "font-medium text-sm mb-0.5"
  title.textContent = String(props.name)
  el.appendChild(title)

  const subtitle = document.createElement("div")
  subtitle.className = "opacity-60 mb-1.5"
  subtitle.textContent = props.carrier ? `${component} · ${String(props.carrier)}` : component
  el.appendChild(subtitle)

  for (const [k, v] of Object.entries(props)) {
    if (!k.startsWith("kf:")) continue
    const field = k.slice(3)
    const fmt = spec.format?.[field]
    const row = document.createElement("div")
    row.className = "flex justify-between gap-3"
    const label = document.createElement("span")
    label.className = "opacity-60"
    label.textContent = field
    const value = document.createElement("span")
    value.textContent = fmt ? fmt(v) : typeof v === "number" ? formatNumber(v) : String(v)
    row.append(label, value)
    el.appendChild(row)
  }

  return el
}

export default function MapView({ networkId }: { networkId: string }) {
  const { data: network, isLoading: networkLoading } = useNetwork(networkId)
  const counts = componentCounts(network?.components_count)
  const { data: geo, isLoading, error } = useNetworkGeodata(networkId, counts)
  const { colorFor, nameFor } = useCarrierColors(networkId)
  const isDark = useIsDark()
  const selection = useSelection()
  const select = useSelect()

  const containerRef = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MlMap | null>(null)
  const popupRef = useRef<Popup | null>(null)
  const fittedRef = useRef<string | null>(null)
  const selectedEdgesRef = useRef<string[]>([])
  const selectedBusRef = useRef<string | null>(null)
  const [styleReady, setStyleReady] = useState(0)
  // Bumped after every (re-)add. Layers come back with default visibility and no
  // feature-state, so the effects that own those have to run again behind it.
  const [layersReady, setLayersReady] = useState(0)
  const [toggles, setToggles] = useState<LayerToggles>({
    Bus: true,
    Line: true,
    Link: true,
    Transformer: true,
    injectors: true,
  })
  const [legendOpen, setLegendOpen] = useState(true)

  const colored = useMemo(() => (geo ? colorize(geo, colorFor) : null), [geo, colorFor])
  const clusterMode = (geo?.buses.features.length ?? 0) > CLUSTER_THRESHOLD

  // --- Map lifecycle -------------------------------------------------------

  useEffect(() => {
    if (!containerRef.current || mapRef.current) return
    const map = new maplibregl.Map({
      container: containerRef.current,
      style: basemapStyle(useThemeStore.getState().isDark),
      center: [10, 50],
      zoom: 3,
      attributionControl: { compact: true },
    })
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right")
    map.setMissingStyleImageResolver((id) => {
      const parsed = parseMarkerImageId(id)
      if (parsed && !map.hasImage(id)) {
        map.addImage(id, markerImage(parsed.shape, parsed.color, cssVar("--background")), { pixelRatio: 2 })
      }
    })
    map.on("load", () => setStyleReady((n) => n + 1))
    mapRef.current = map
    return () => {
      popupRef.current?.remove()
      map.remove()
      mapRef.current = null
    }
  }, [])

  // Theme switch: swap basemap style, then re-add data layers on style.load.
  // Keyed on the theme actually applied, not a first-run flag: a remount (React
  // strict mode) leaves the flag spent but hands us a fresh map whose style is
  // still loading, and listImages() throws on that.
  const appliedThemeRef = useRef(isDark)
  useEffect(() => {
    const map = mapRef.current
    if (!map || appliedThemeRef.current === isDark) return
    appliedThemeRef.current = isDark
    // Drop cached marker images so the resolver regenerates them with the new
    // theme's halo. listImages() throws while the style is still loading, and
    // before that first load there are no images to evict anyway.
    if (map.isStyleLoaded()) {
      for (const id of map.listImages()) {
        if (parseMarkerImageId(id)) map.removeImage(id)
      }
    }
    map.setStyle(basemapStyle(isDark))
    map.once("style.load", () => setStyleReady((n) => n + 1))
  }, [isDark])

  // (Re-)add sources and layers whenever data or the base style changes.
  useEffect(() => {
    const map = mapRef.current
    if (!map || !colored || !geo || styleReady === 0) return

    const addAll = () => {
      for (const layer of ["injectors", "buses", "clusters", "edges"]) {
        if (map.getLayer(layer)) map.removeLayer(layer)
      }
      for (const source of ["edges", "buses", "injectors"]) {
        if (map.getSource(source)) map.removeSource(source)
      }

      map.addSource("edges", { type: "geojson", data: colored.edges, promoteId: "name" })
      map.addSource("buses", {
        type: "geojson",
        data: colored.buses,
        promoteId: "name",
        ...(clusterMode ? { cluster: true, clusterRadius: 45 } : {}),
      })
      map.addSource("injectors", { type: "geojson", data: colored.injectors, promoteId: "name" })

      const maxCap = Math.max(geo.maxCap, 1)
      map.addLayer({
        id: "edges",
        type: "line",
        source: "edges",
        layout: { "line-cap": "round" },
        paint: {
          "line-color": [
            "case",
            ["boolean", ["feature-state", "selected"], false],
            SELECT_COLOR,
            ["get", "color"],
          ],
          "line-width": [
            "+",
            ["case", ["boolean", ["feature-state", "selected"], false], 1.5, 0],
            ["interpolate", ["linear"], ["coalesce", ["get", "cap"], 0], 0, 1.2, maxCap, 6],
          ],
          "line-opacity": 0.85,
        },
      })

      if (clusterMode) {
        map.addLayer({
          id: "clusters",
          type: "circle",
          source: "buses",
          filter: ["has", "point_count"],
          paint: {
            "circle-color": cssVar("--primary"),
            "circle-opacity": 0.7,
            "circle-radius": ["interpolate", ["linear"], ["get", "point_count"], 2, 8, 500, 24],
            "circle-stroke-width": 1.5,
            "circle-stroke-color": cssVar("--background"),
          },
        })
      }

      map.addLayer({
        id: "buses",
        type: "circle",
        source: "buses",
        ...(clusterMode ? { filter: ["!", ["has", "point_count"]] } : {}),
        paint: {
          "circle-color": ["get", "color"],
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 3.5, 8, 6, 12, 9],
          "circle-stroke-width": [
            "case",
            ["boolean", ["feature-state", "selected"], false],
            3,
            ["boolean", ["feature-state", "hover"], false],
            2.5,
            1.5,
          ],
          "circle-stroke-color": [
            "case",
            ["boolean", ["feature-state", "selected"], false],
            SELECT_COLOR,
            cssVar("--background"),
          ],
        },
      })

      if (!clusterMode) {
        map.addLayer({
          id: "injectors",
          type: "symbol",
          source: "injectors",
          layout: {
            "icon-image": ["get", "icon"],
            "icon-size": 0.5,
            "icon-offset": ["get", "offset"],
            "icon-allow-overlap": true,
            "icon-ignore-placement": true,
          },
        })
      }

      if (geo.bounds && fittedRef.current !== networkId) {
        fittedRef.current = networkId
        map.fitBounds(geo.bounds, { padding: 80, maxZoom: 9, duration: 400 })
      }

      // Selection lived in feature-state and visibility in the layer definitions,
      // both of which just went away with the old layers.
      selectedEdgesRef.current = []
      selectedBusRef.current = null
      setLayersReady((n) => n + 1)
    }

    if (map.isStyleLoaded()) addAll()
    else map.once("style.load", addAll)
  }, [colored, geo, styleReady, clusterMode, networkId])

  // Layer visibility toggles.
  useEffect(() => {
    const map = mapRef.current
    if (!map || styleReady === 0) return
    const apply = () => {
      if (map.getLayer("buses"))
        map.setLayoutProperty("buses", "visibility", toggles.Bus ? "visible" : "none")
      if (map.getLayer("injectors"))
        map.setLayoutProperty("injectors", "visibility", toggles.injectors ? "visible" : "none")
      if (map.getLayer("edges")) {
        const hidden = (["Line", "Link", "Transformer"] as const).filter((c) => !toggles[c])
        map.setFilter(
          "edges",
          hidden.length ? ["!", ["in", ["get", "component"], ["literal", hidden]]] : null,
        )
      }
    }
    if (map.isStyleLoaded()) apply()
    else map.once("idle", apply)
  }, [toggles, styleReady, layersReady])

  // --- Selection sync (map <-> workspace store) ----------------------------

  useEffect(() => {
    const map = mapRef.current
    if (!map || !geo || styleReady === 0 || !map.getSource("edges")) return

    for (const id of selectedEdgesRef.current) {
      map.setFeatureState({ source: "edges", id }, { selected: false })
    }
    selectedEdgesRef.current = []
    if (selectedBusRef.current) {
      map.setFeatureState({ source: "buses", id: selectedBusRef.current }, { selected: false })
      selectedBusRef.current = null
    }

    if (!selection) return
    if (selection.component === "Bus") {
      map.setFeatureState({ source: "buses", id: selection.id }, { selected: true })
      selectedBusRef.current = selection.id
      for (const [edgeName, [b0, b1]] of Object.entries(geo.edgeBuses)) {
        if (b0 === selection.id || b1 === selection.id) {
          map.setFeatureState({ source: "edges", id: edgeName }, { selected: true })
          selectedEdgesRef.current.push(edgeName)
        }
      }
    } else if (["Line", "Link", "Transformer"].includes(selection.component)) {
      const edgeName = `${selection.component}:${selection.id}`
      if (geo.edgeBuses[edgeName]) {
        map.setFeatureState({ source: "edges", id: edgeName }, { selected: true })
        selectedEdgesRef.current.push(edgeName)
      }
    }
  }, [selection, geo, styleReady, layersReady])

  // --- Pointer interactions ------------------------------------------------

  useEffect(() => {
    const map = mapRef.current
    if (!map || styleReady === 0) return

    let hoveredBus: string | null = null
    const layers = () => ["buses", "injectors", "edges"].filter((l) => map.getLayer(l))

    const onMove = (e: maplibregl.MapMouseEvent) => {
      const features = map.queryRenderedFeatures(e.point, { layers: layers() })
      map.getCanvas().style.cursor = features.length ? "pointer" : ""
      const bus = features.find((f) => f.layer.id === "buses" && !f.properties?.cluster)
      const busId = bus ? String(bus.properties?.name) : null
      if (hoveredBus && hoveredBus !== busId) {
        map.setFeatureState({ source: "buses", id: hoveredBus }, { hover: false })
      }
      if (busId) map.setFeatureState({ source: "buses", id: busId }, { hover: true })
      hoveredBus = busId
    }

    const onClick = (e: maplibregl.MapMouseEvent) => {
      const features = map.queryRenderedFeatures(e.point, { layers: layers() })
      const feature = features[0]
      if (!feature) return
      if (feature.properties?.cluster) {
        map.easeTo({ center: e.lngLat, zoom: map.getZoom() + 2 })
        return
      }
      const props = feature.properties as Record<string, unknown>
      const component = String(props.component)
      const name = String(props.name)

      select(component, name)

      popupRef.current?.remove()
      popupRef.current = new maplibregl.Popup({ closeButton: true, maxWidth: "320px" })
        .setLngLat(e.lngLat)
        .setDOMContent(buildPopupContent(props))
        .addTo(map)
    }

    map.on("mousemove", onMove)
    map.on("click", onClick)
    return () => {
      map.off("mousemove", onMove)
      map.off("click", onClick)
    }
  }, [styleReady, select])

  // --- Render --------------------------------------------------------------

  const legendCarriers = geo?.carriersPresent ?? []

  return (
    <div className="relative h-full w-full">
      <div ref={containerRef} className="h-full w-full" />

      {(isLoading || networkLoading) && (
        <div className="absolute inset-0 flex items-center justify-center bg-background/60">
          <div className="flex items-center gap-2 rounded-md border bg-card px-4 py-2 text-sm">
            <Loader2 className="size-4 animate-spin" />
            Loading network geometry…
          </div>
        </div>
      )}

      {/* No counts means the geodata query never runs, so this is where that ends
          rather than a spinner nothing will ever resolve. */}
      {!networkLoading && !counts && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="flex flex-col items-center gap-2 rounded-md border bg-card px-6 py-4 text-sm">
            <MapPinOff className="size-6 text-muted-foreground" />
            <span>This network reports no components.</span>
          </div>
        </div>
      )}

      {error != null && (
        <div className="absolute inset-x-0 top-3 mx-auto w-fit rounded-md border bg-card px-4 py-2 text-sm text-destructive">
          Failed to load geodata: {error instanceof Error ? error.message : String(error)}
        </div>
      )}

      {geo && !geo.hasGeo && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="flex flex-col items-center gap-2 rounded-md border bg-card px-6 py-4 text-sm">
            <MapPinOff className="size-6 text-muted-foreground" />
            <span>This network has no usable bus coordinates.</span>
          </div>
        </div>
      )}

      {geo && geo.hasGeo && (
        <Card className="absolute bottom-6 left-3 max-h-[60%] w-52 gap-0 bg-card/95 py-0 text-sm backdrop-blur">
          <button
            className="flex w-full items-center gap-2 px-3 py-2 font-medium"
            onClick={() => setLegendOpen((o) => !o)}
          >
            <Layers className="size-4" />
            Legend
          </button>
          {legendOpen && (
            <div className="max-h-72 overflow-y-auto px-3 pb-3">
              <div className="mb-1 text-xs font-medium uppercase tracking-wide text-muted-foreground">
                Layers
              </div>
              {(
                [
                  ["Bus", "Buses"],
                  ["Line", "Lines"],
                  ["Link", "Links"],
                  ["Transformer", "Transformers"],
                  ["injectors", "Injectors"],
                ] as const
              ).map(([key, label]) => (
                <label key={key} className="flex cursor-pointer items-center gap-2 py-0.5">
                  <Checkbox
                    checked={toggles[key]}
                    onCheckedChange={(checked) =>
                      setToggles((t) => ({ ...t, [key]: checked === true }))
                    }
                  />
                  {label}
                </label>
              ))}
              {legendCarriers.length > 0 && (
                <>
                  <div className="mb-1 mt-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
                    Carriers
                  </div>
                  {legendCarriers.map((c) => (
                    <div key={c} className="flex items-center gap-2 py-0.5">
                      <CarrierSwatch color={colorFor(c)} />
                      <span className="truncate">{nameFor(c)}</span>
                    </div>
                  ))}
                </>
              )}
            </div>
          )}
        </Card>
      )}
    </div>
  )
}
