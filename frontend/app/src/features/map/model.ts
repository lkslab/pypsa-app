import type { MapPayload } from "@/features/charts"
import type { Bounds, Scene, ScenePick } from "@/components/map"
import type { Board, BoardFigure } from "@/lib/api/types"
import { mapLayer, withOpacity, type MapLayer, type LayerHover, type LayerLegend } from "./scene"

export type LayerRender =
  | { kind: "ready"; payload: MapPayload }
  | { kind: "state"; text: string; code?: string }
  | { kind: "pending" }

export interface LayerRow {
  entryId: string
  title: string
  file: string
  origin: string
  hidden: boolean
  opacity: number
  legend: LayerLegend | null
  stateText: string | null
  layer: MapLayer | null
}

export interface HoverBlock {
  entryId: string
  title: string
  file: string
  hover: LayerHover
}

const SEPARATOR = "|"

const fileOf = ({ definition }: BoardFigure): string => {
  if (definition.source === "capacity_map") return definition.networks[0] ?? ""
  if (definition.source !== "grid" && definition.source !== "geometry")
    throw new Error(`map layer with source ${definition.source}`)
  return definition.files[0] ?? ""
}

function originText(figure: BoardFigure): string {
  if (figure.origin === "asked") return "Asked for in chat"
  if (figure.origin === "adjusted") return "Adjusted in chat"
  return `Added from ${figure.gist ?? "a figure"}`
}

/** The board's layers as panel rows, top-first (the reverse of position order). */
export function buildRows(
  board: Board,
  renders: Record<string, LayerRender>,
  off: string[],
  alpha: Record<string, number>,
  isDark: boolean,
): LayerRow[] {
  const hiddenIds = new Set(off)
  return board.figures
    .map((figure): LayerRow => {
      const render = renders[figure.entry_id]
      const layer = render?.kind === "ready" ? mapLayer(render.payload, isDark) : null
      return {
        entryId: figure.entry_id,
        title: figure.title,
        file: fileOf(figure),
        origin: originText(figure),
        hidden: hiddenIds.has(figure.entry_id),
        opacity: alpha[figure.entry_id] ?? layer?.defaultOpacity ?? 1,
        legend: layer?.legend ?? null,
        stateText: render?.kind === "state" ? render.text : null,
        layer,
      }
    })
    .reverse()
}

/** One Scene of the visible ready rows, bottom-to-top, with the union of their bounds. */
export function buildScene(rows: LayerRow[]): {
  scene: Scene
  bounds: Bounds | null
} {
  const scene: Scene = {
    points: [],
    lines: [],
    rasters: [],
    shapes: [],
    hidden: new Set(),
  }
  let bounds: Bounds | null = null
  for (const row of [...rows].reverse()) {
    if (row.hidden || !row.layer) continue
    const layer = withOpacity(row.layer.scene, row.opacity)
    const prefix = `${row.entryId}${SEPARATOR}`
    scene.rasters.push(...layer.rasters.map((r) => ({ ...r, id: prefix + r.id })))
    scene.shapes.push(...layer.shapes.map((s) => ({ ...s, id: prefix + s.id })))
    scene.points.push(...layer.points.map((p) => ({ ...p, id: prefix + p.id })))
    const b = row.layer.bounds
    bounds = bounds
      ? {
          west: Math.min(bounds.west, b.west),
          south: Math.min(bounds.south, b.south),
          east: Math.max(bounds.east, b.east),
          north: Math.max(bounds.north, b.north),
        }
      : b
  }
  return { scene, bounds }
}

/** One block per layer with a hit, in panel order; picks that miss are omitted. */
export function hoverBlocks(rows: LayerRow[], picks: ScenePick[]): HoverBlock[] {
  const hits = new Map<string, LayerHover>()
  for (const pick of picks) {
    const cut = pick.id.indexOf(SEPARATOR)
    if (cut < 0) throw new Error(`unprefixed pick ${pick.id}`)
    const entryId = pick.id.slice(0, cut)
    if (hits.has(entryId)) continue
    const row = rows.find((r) => r.entryId === entryId)
    const hover = row?.layer?.hover({ ...pick, id: pick.id.slice(cut + 1) })
    if (hover) hits.set(entryId, hover)
  }
  return rows.flatMap((row) => {
    const hover = hits.get(row.entryId)
    return hover ? [{ entryId: row.entryId, title: row.title, file: row.file, hover }] : []
  })
}
