/** The selection stage's pure half: set arithmetic for click and lasso, the branch key, and pick and search lookups. */
import type { ScenePick } from "@/components/map"
import type { MapGeoResponse } from "@/lib/api/types"
import type { BusGlyph, MapGlyphs } from "../glyphs/glyphs"

export type MapMode = "pan" | "lasso"

export type Selection = ReadonlySet<string>

const EMPTY: Selection = new Set()

/** `key`'s membership in `set` flipped. */
export function toggle(set: ReadonlySet<string>, key: string): Set<string> {
  const next = new Set(set)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  return next
}

/** A plain click replaces the selection, a shift-click toggles one location. */
export function click(sel: Selection, loc: string, shift: boolean): Selection {
  return shift ? toggle(sel, loc) : new Set([loc])
}

/** A lasso adds its catch to the selection, a shift-lasso removes it instead. */
export function lasso(sel: Selection, locs: Iterable<string>, shift: boolean): Selection {
  const next = new Set(sel)
  for (const loc of locs) {
    if (shift) next.delete(loc)
    else next.add(loc)
  }
  return next
}

export function clear(): Selection {
  return EMPTY
}

/** One selected branch, identified by its component and payload name. */
export interface SelectedBranch {
  component: string
  name: string
}

/** A branch's storage key and scene line id, e.g. `Line:l1`. */
export function branchKeyOf(b: SelectedBranch): string {
  return `${b.component}:${b.name}`
}

/** Inverse of `branchKeyOf`, the empty string parsing to null. */
export function parseBranch(raw: string): SelectedBranch | null {
  if (raw === "") return null
  const i = raw.indexOf(":")
  if (i < 0) return null
  return { component: raw.slice(0, i), name: raw.slice(i + 1) }
}

/** The index of a branch in `geo.edges`, -1 when the payload has no such edge. */
function edgeIndexOf(geo: MapGeoResponse, branch: SelectedBranch): number {
  const { component, name } = geo.edges
  return name.findIndex((n, i) => n === branch.name && component[i] === branch.component)
}

export type ResolvedPick =
  | { kind: "bus"; glyph: BusGlyph }
  | { kind: "edge"; index: number; component: string; name: string }

/** An engine pick in the section's terms: a point id is a bus glyph, a line id a branch key. Null for an id the payload lacks. */
export function resolvePick(
  pick: ScenePick,
  glyphs: MapGlyphs,
  geo: MapGeoResponse,
): ResolvedPick | null {
  if (pick.kind === "point") {
    const glyph = glyphs.buses.find((g) => g.id === pick.id)
    return glyph ? { kind: "bus", glyph } : null
  }
  const branch = parseBranch(pick.id)
  if (!branch) return null
  const index = edgeIndexOf(geo, branch)
  return index >= 0 ? { kind: "edge", index, ...branch } : null
}

/** Locations whose name contains the trimmed query, case-insensitively, in payload order. */
export function searchHits(geo: MapGeoResponse, query: string): string[] {
  const q = query.trim().toLowerCase()
  if (!q) return []
  return geo.locations.name.filter((name) => name.toLowerCase().includes(q))
}

export type InspectorTarget =
  | { kind: "bus"; index: number }
  | { kind: "branch"; index: number }
  | { kind: "set"; locations: string[] }

/** What the inspector shows, a branch counting only while no location is selected since bus picks never clear it. */
export function inspectorTargetOf(
  selection: Selection,
  branch: SelectedBranch | null,
  glyphs: MapGlyphs,
  geo: MapGeoResponse,
): InspectorTarget | null {
  if (selection.size === 1) {
    const [location] = selection
    const glyph = glyphs.buses.find((g) => g.id === location)
    return glyph ? { kind: "bus", index: glyph.index } : null
  }
  if (selection.size > 1) return { kind: "set", locations: [...selection] }
  if (branch) {
    const index = edgeIndexOf(geo, branch)
    return index >= 0 ? { kind: "branch", index } : null
  }
  return null
}
