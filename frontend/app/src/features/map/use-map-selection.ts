/**
 * The map lens' interaction state: what is picked, hovered, lassoed,
 * searched and inspected. Owns the `map` tab-state shape (`MapTabState`),
 * the hover card's flip-to-fit layout effect, the click and hover handlers
 * deck.gl calls back into, the lasso pointer sequence, search-and-fly-to,
 * the visibility toggles and the inspector's derived target.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import type { MapGeoResponse } from "@/lib/api/client"
import type { useSetTabState } from "@/stores/tab-context"
import { lassoHits, type LngLat } from "./geometry"
import type { HoverTarget } from "./hover"
import type { InspectorTarget } from "./inspector"
import type { BranchKey } from "./layers"
import type { BusGlyph } from "./model"
import type { Basemap } from "./palette"
import { branchKeyOf, clear, click, lasso, parseBranch, type MapMode, type Selection, type SelectedBranch } from "./selection"
import type { ClickHandler, HoverHandler, Maplibre } from "./use-maplibre"

/** A row deck.gl hands back from a pick: a glyph index for the pies/dots layers, an edge index for edges. */
interface PickedRow {
  i: number
}

interface HoverState {
  target: HoverTarget
  x: number
  y: number
}

// A pick on the "flows" layer (the arrow triangles drawn under the flow
// metric) is keyed by the same edge index as "edges" - hover and click treat
// it identically to a pick on the edge line itself. Pure, so it lives at
// module scope rather than being reallocated as a closure every render.
function isEdgeLayer(id: string | undefined): boolean {
  return id === "edges" || id === "flows"
}

export interface MapTabState {
  selection: string[]
  mode: MapMode
  hidden: BranchKey[]
  // "" means unset, the default tracks the app theme until the user picks
  // one explicitly, at which point the real choice is persisted here.
  basemap: Basemap | ""
  branch: string
  hiddenCarriers: string[]
  geometry: boolean
}

export interface MapSelection {
  selection: Selection
  selectedBranch: SelectedBranch | null
  selectionCount: number
  hidden: Set<BranchKey>
  hiddenCarriers: Set<string>
  clearSelection(): void
  toggleHiddenLayer(key: BranchKey): void
  toggleHiddenCarrier(id: string): void
  onMapClick: ClickHandler
  onMapHover: HoverHandler
  onSurfaceKeyDown(e: React.KeyboardEvent<HTMLDivElement>): void
  hover: { target: HoverTarget; x: number; y: number } | null
  hoverCardRef: React.RefObject<HTMLDivElement | null>
  cardOffset: { left: number; top: number }
  lasso: {
    points: [number, number][]
    onDown(e: React.PointerEvent<SVGSVGElement>): void
    onMove(e: React.PointerEvent<SVGSVGElement>): void
    onUp(e: React.PointerEvent<SVGSVGElement>): void
    onCancel(): void
  }
  search: { query: string; onQuery(q: string): void; hits: string[]; onPick(loc: string): void }
  inspectorTarget: InspectorTarget | null
  onInspectorSelect(location: string): void
  onShowInTables(component: string, row: string): void
}

export function useMapSelection(args: {
  mapState: MapTabState
  setMapState(patch: Partial<MapTabState>): void
  setTabState: ReturnType<typeof useSetTabState>
  geo: MapGeoResponse | undefined
  // Read through a ref inside onMapClick rather than depended on directly -
  // layers.glyphs is only known once useMapLayers runs, after this hook, so
  // onMapClick resolves a pick against whatever glyph list was last stored
  // here instead of forcing a call-order cycle between the two hooks.
  glyphs: BusGlyph[]
  map: Pick<Maplibre, "mapRef" | "containerRef">
}): MapSelection {
  const { mapState, setMapState, setTabState, geo, glyphs, map } = args

  const selection: Selection = useMemo(() => new Set(mapState.selection), [mapState.selection])
  const hidden = useMemo(() => new Set(mapState.hidden), [mapState.hidden])
  const hiddenCarriers = useMemo(() => new Set(mapState.hiddenCarriers), [mapState.hiddenCarriers])
  const selectedBranch = useMemo(() => parseBranch(mapState.branch), [mapState.branch])
  // A non-empty location selection always wins the count - clicking or
  // lasso-selecting buses after an edge selection never clears `branch`, so
  // falling back to it once `selection` is non-empty would show a stale "1".
  const selectionCount = selection.size > 0 ? selection.size : selectedBranch ? 1 : 0
  const clearSelection = useCallback(() => setMapState({ selection: [], branch: "" }), [setMapState])

  const glyphsRef = useRef(glyphs)
  glyphsRef.current = glyphs

  const [hover, setHover] = useState<HoverState | null>(null)
  const hoverCardRef = useRef<HTMLDivElement>(null)
  // The card anchors at pointer+12px, then flips to the other side of the
  // pointer along whichever axis would otherwise push it past the map
  // container's edge - measured against the card's actual rendered size, so
  // content-dependent height (a bus card's breakdown rows vs. an edge card's
  // fixed three lines) is accounted for rather than an assumed constant.
  const [cardOffset, setCardOffset] = useState<{ left: number; top: number }>({ left: 0, top: 0 })
  useLayoutEffect(() => {
    const container = map.containerRef.current
    const card = hoverCardRef.current
    if (!hover || !container || !card) return
    const containerWidth = container.clientWidth
    const containerHeight = container.clientHeight
    const left = hover.x + 12 + card.offsetWidth > containerWidth ? hover.x - 12 - card.offsetWidth : hover.x + 12
    const top = hover.y + 12 + card.offsetHeight > containerHeight ? hover.y - 12 - card.offsetHeight : hover.y + 12
    setCardOffset({ left: Math.max(0, left), top: Math.max(0, top) })
  }, [hover, map.containerRef])

  const onMapHover = useCallback<HoverHandler>((info) => {
    if (!info.object) {
      setHover(null)
      return
    }
    const row = info.object as PickedRow
    if (info.layer?.id === "pies" || info.layer?.id === "dots") {
      setHover({ target: { kind: "bus", index: row.i }, x: info.x, y: info.y })
      return
    }
    if (isEdgeLayer(info.layer?.id)) {
      setHover({ target: { kind: "edge", index: row.i }, x: info.x, y: info.y })
      return
    }
    setHover(null)
  }, [])

  const onMapClick = useCallback<ClickHandler>(
    (info, event) => {
      if (mapState.mode !== "pan" || !geo) return
      const shift = (event.srcEvent as MouseEvent | undefined)?.shiftKey ?? false
      if (!info.object) {
        setMapState({ selection: [], branch: "" })
        return
      }
      const row = info.object as PickedRow
      if (isEdgeLayer(info.layer?.id)) {
        const branch = { component: geo.edges.component[row.i], name: geo.edges.name[row.i] }
        setMapState({ branch: branchKeyOf(branch), selection: [] })
        return
      }
      if (info.layer?.id === "pies" || info.layer?.id === "dots") {
        const glyph = glyphsRef.current[row.i]
        if (!glyph) return
        setMapState({ selection: [...click(selection, glyph.location, shift)] })
      }
    },
    [mapState.mode, geo, selection, setMapState],
  )

  // A carrier switch (or any refetch) swaps `geo` for a payload with its own
  // index space. A hover card's `index` would otherwise point at whatever row
  // now sits at that position in the new payload, right or wrong.
  useEffect(() => {
    setHover(null)
  }, [geo])

  // Scoped to the map surface itself (focused on interaction below), not a
  // window listener. An Escape that closes the search popover's input, a
  // dialog elsewhere, or lands in another split-view MapView must not clear
  // this one's selection, only an Escape actually aimed at this map.
  const onSurfaceKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Escape") return
    setMapState({ selection: [], branch: "" })
  }

  const [lassoPoints, setLassoPoints] = useState<[number, number][]>([])
  const lassoDragging = useRef(false)

  const screenPoint = (e: { clientX: number; clientY: number }): [number, number] => {
    const rect = map.containerRef.current!.getBoundingClientRect()
    return [e.clientX - rect.left, e.clientY - rect.top]
  }

  const onLassoDown = (e: React.PointerEvent<SVGSVGElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId)
    lassoDragging.current = true
    setLassoPoints([screenPoint(e)])
  }

  const onLassoMove = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!lassoDragging.current) return
    setLassoPoints((pts) => [...pts, screenPoint(e)])
  }

  /** A pointer lost mid-drag (touch scroll takeover, browser gesture), reset
   * the same as pointer-up, minus committing anything to the selection. */
  const onLassoCancel = () => {
    lassoDragging.current = false
    setLassoPoints([])
  }

  const onLassoUp = (e: React.PointerEvent<SVGSVGElement>) => {
    if (!lassoDragging.current || !map.mapRef.current || !geo) {
      lassoDragging.current = false
      setLassoPoints([])
      return
    }
    lassoDragging.current = false
    const mapInstance = map.mapRef.current
    const polygon: LngLat[] = lassoPoints.map(([x, y]) => {
      const ll = mapInstance.unproject([x, y])
      return [ll.lng, ll.lat]
    })
    setLassoPoints([])
    if (polygon.length < 3) return
    const hits = lassoHits(geo, polygon)
    setMapState({ selection: [...lasso(selection, hits, e.shiftKey)] })
  }

  const [query, setQuery] = useState("")
  const hits = useMemo(() => {
    if (!geo || !query.trim()) return []
    const q = query.trim().toLowerCase()
    const out: string[] = []
    for (const name of geo.locations.name) {
      if (!name.toLowerCase().includes(q)) continue
      out.push(name)
      if (out.length >= 8) break
    }
    return out
  }, [geo, query])

  const onSearchPick = useCallback(
    (loc: string) => {
      setMapState({ selection: [...click(clear(), loc, false)] })
      if (!geo || !map.mapRef.current) return
      const idx = geo.locations.name.indexOf(loc)
      if (idx < 0) return
      const mapInstance = map.mapRef.current
      mapInstance.flyTo({ center: [geo.locations.x[idx], geo.locations.y[idx]], zoom: Math.max(mapInstance.getZoom(), 7) })
    },
    [geo, setMapState, map.mapRef],
  )

  const toggleHiddenLayer = useCallback(
    (key: BranchKey) => {
      const next = new Set(hidden)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      setMapState({ hidden: [...next] })
    },
    [hidden, setMapState],
  )

  const toggleHiddenCarrier = useCallback(
    (carrierId: string) => {
      const next = new Set(hiddenCarriers)
      if (next.has(carrierId)) next.delete(carrierId)
      else next.add(carrierId)
      setMapState({ hiddenCarriers: [...next] })
    },
    [hiddenCarriers, setMapState],
  )

  // A single location resolves to its bus, several to a set, an edge (only
  // once no location is selected - see the selectionCount comment above) to
  // its branch. Null when nothing is selected, which unmounts the panel.
  const inspectorTarget: InspectorTarget | null = useMemo(() => {
    if (!geo) return null
    if (selection.size === 1) {
      const [location] = selection
      const index = geo.locations.name.indexOf(location)
      return index >= 0 ? { kind: "bus", index } : null
    }
    if (selection.size > 1) return { kind: "set", locations: [...selection] }
    if (selectedBranch) {
      const index = geo.edges.name.findIndex(
        (name, i) => geo.edges.component[i] === selectedBranch.component && name === selectedBranch.name,
      )
      return index >= 0 ? { kind: "branch", index } : null
    }
    return null
  }, [geo, selection, selectedBranch])

  const onInspectorSelect = useCallback(
    (location: string) => setMapState({ selection: [...click(clear(), location, false)] }),
    [setMapState],
  )

  const onShowInTables = useCallback(
    (component: string, row: string) =>
      setTabState({ view: "tables", component, row, [`tables:${component}`]: { search: row, offset: 0 } }),
    [setTabState],
  )

  return {
    selection,
    selectedBranch,
    selectionCount,
    hidden,
    hiddenCarriers,
    clearSelection,
    toggleHiddenLayer,
    toggleHiddenCarrier,
    onMapClick,
    onMapHover,
    onSurfaceKeyDown,
    hover,
    hoverCardRef,
    cardOffset,
    lasso: { points: lassoPoints, onDown: onLassoDown, onMove: onLassoMove, onUp: onLassoUp, onCancel: onLassoCancel },
    search: { query, onQuery: setQuery, hits, onPick: onSearchPick },
    inspectorTarget,
    onInspectorSelect,
    onShowInTables,
  }
}
