/** The selection stage's hook: picks, hover, lasso and search over the glyphs, with the picked set in the map scratch slot. */
import { useCallback, useEffect, useMemo, useState, type RefObject } from "react"
import {
  lassoHits,
  type LngLat,
  type MapCanvasHandle,
  type SceneHover,
  type ScenePick,
  type Viewport,
} from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import { useScratch, useTabEntry } from "@/workspace"
import type { MapGlyphs } from "../glyphs/glyphs"
import type { HoverTarget } from "./hover"
import {
  branchKeyOf,
  clear,
  click,
  inspectorTargetOf,
  lasso,
  parseBranch,
  resolvePick,
  searchHits,
  type InspectorTarget,
  type MapMode,
  type Selection,
  type SelectedBranch,
} from "./selection"

/** A search pick flies in to at least this zoom, so a hit found from a world view lands on something readable. */
const SEARCH_MIN_ZOOM = 7

interface HoverState {
  target: HoverTarget
  x: number
  y: number
}

export interface MapSelection {
  mode: MapMode
  setMode(mode: MapMode): void
  selection: Selection
  selectedBranch: SelectedBranch | null
  selectionCount: number
  clearSelection(): void
  onPick(pick: ScenePick | null, mods: { shift: boolean }): void
  onHover(hover: SceneHover | null): void
  onLasso(polygon: LngLat[], mods: { shift: boolean }): void
  onSurfaceKeyDown(e: React.KeyboardEvent<HTMLDivElement>): void
  hover: HoverState | null
  search: { query: string; onQuery(q: string): void; hits: string[]; onPick(loc: string): void }
  inspectorTarget: InspectorTarget | null
  onInspectorSelect(location: string): void
  onShowInTables(component: string, row: string): void
}

export function useSelection(args: {
  geo: MapGeoResponse | undefined
  glyphs: MapGlyphs | null
  canvas: RefObject<MapCanvasHandle | null>
  /** The current camera, so a search pick never zooms out. */
  viewport: Viewport | null
}): MapSelection {
  const { geo, glyphs, canvas, viewport } = args
  const [scratch, setScratch] = useScratch("map")
  const { setFields } = useTabEntry()
  const [mode, setMode] = useState<MapMode>("pan")

  const selection: Selection = useMemo(() => new Set(scratch.selection), [scratch.selection])
  const selectedBranch = useMemo(() => parseBranch(scratch.branch), [scratch.branch])
  // Locations win the count, since selecting buses never clears `branch`.
  const selectionCount = selection.size > 0 ? selection.size : selectedBranch ? 1 : 0
  const clearSelection = useCallback(() => setScratch({ selection: [], branch: "" }), [setScratch])

  const [hover, setHover] = useState<HoverState | null>(null)

  const onHover = useCallback(
    (next: SceneHover | null) => {
      const hit = next && geo && glyphs ? resolvePick(next.pick, glyphs, geo) : null
      if (!next || !hit) {
        setHover(null)
        return
      }
      const target: HoverTarget =
        hit.kind === "bus"
          ? { kind: "bus", index: hit.glyph.index }
          : { kind: "edge", index: hit.index }
      setHover({ target, x: next.x, y: next.y })
    },
    [geo, glyphs],
  )

  const onPick = useCallback(
    (pick: ScenePick | null, mods: { shift: boolean }) => {
      if (mode !== "pan" || !geo || !glyphs) return
      if (!pick) {
        setScratch({ selection: [], branch: "" })
        return
      }
      const hit = resolvePick(pick, glyphs, geo)
      if (!hit) return
      if (hit.kind === "edge") setScratch({ branch: branchKeyOf(hit), selection: [] })
      else setScratch({ selection: [...click(selection, hit.glyph.location, mods.shift)] })
    },
    [mode, geo, glyphs, selection, setScratch],
  )

  const onLasso = useCallback(
    (polygon: LngLat[], mods: { shift: boolean }) => {
      if (!glyphs) return
      setScratch({ selection: [...lasso(selection, lassoHits(glyphs.buses, polygon), mods.shift)] })
    },
    [glyphs, selection, setScratch],
  )

  // A new `geo` has its own index space, so a hover card's `index` would point at the wrong row.
  useEffect(() => {
    setHover(null)
  }, [geo])

  // Surface-scoped rather than a window listener, so an Escape aimed elsewhere does not clear this selection.
  const onSurfaceKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Escape") return
    setScratch({ selection: [], branch: "" })
  }

  const [query, setQuery] = useState("")
  const hits = useMemo(() => (geo ? searchHits(geo, query) : []), [geo, query])

  const onSearchPick = useCallback(
    (loc: string) => {
      setScratch({ selection: [...click(clear(), loc, false)] })
      const glyph = glyphs?.buses.find((g) => g.id === loc)
      if (!glyph) return
      canvas.current?.flyTo(glyph.position, Math.max(viewport?.zoom ?? 0, SEARCH_MIN_ZOOM))
    },
    [glyphs, setScratch, canvas, viewport],
  )

  const inspectorTarget = useMemo(
    () => (geo && glyphs ? inspectorTargetOf(selection, selectedBranch, glyphs, geo) : null),
    [geo, glyphs, selection, selectedBranch],
  )

  const onInspectorSelect = useCallback(
    (location: string) => setScratch({ selection: [...click(clear(), location, false)] }),
    [setScratch],
  )

  const onShowInTables = useCallback(
    (component: string, row: string) => setFields({ section: "tables", component, row }),
    [setFields],
  )

  return {
    mode,
    setMode,
    selection,
    selectedBranch,
    selectionCount,
    clearSelection,
    onPick,
    onHover,
    onLasso,
    onSurfaceKeyDown,
    hover,
    search: { query, onQuery: setQuery, hits, onPick: onSearchPick },
    inspectorTarget,
    onInspectorSelect,
    onShowInTables,
  }
}
