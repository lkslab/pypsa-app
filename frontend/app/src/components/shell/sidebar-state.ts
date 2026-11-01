/**
 * The sidebar's own state: whether it is expanded, which explorer categories
 * are folded, pinned ids per project, and the recently visited projects.
 * Persisted as one record under `pypsa-sidebar`.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"
import { KINDS, type TabKindId } from "@/workspace"

/** Recent-project list length. */
export const RECENTS_CAP = 5

export interface SidebarState {
  /** true means the sidebar is expanded. */
  sidebar: boolean
  /** Explorer category names folded shut, global across projects. Empty means all open. */
  foldedCategories: string[]
  /** Per project id, per kind, pinned ids (a network's id is its record path). */
  pins: Record<string, Partial<Record<TabKindId, string[]>>>
  /** Visited projects, most recent first, capped at RECENTS_CAP. */
  recentProjects: string[]
  toggleSidebar: () => void
  setSidebar: (open: boolean) => void
  /** Fold or unfold an explorer category (Networks/Reports) for every project. */
  toggleCategory: (category: string) => void
  togglePin: (projectId: string, kind: TabKindId, id: string) => void
  /** Drop pinned ids of `kind` not in `liveIds`. No-op (same state object) when nothing changes. */
  prunePins: (projectId: string, kind: TabKindId, liveIds: ReadonlySet<string>) => void
  /** Put a project at the head of recents, deduped and capped. */
  visitProject: (projectId: string) => void
}

type SidebarData = Pick<SidebarState, "sidebar" | "foldedCategories" | "pins" | "recentProjects">

/** Pinnable kinds, read at hydration. */
const pinKinds = (): TabKindId[] =>
  Object.values(KINDS)
    .filter((k) => k.pins)
    .map((k) => k.id)

/** String entries only, deduped, order preserved. */
const cleanIds = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((id): id is string => typeof id === "string"))] : []

/** Known kinds with string ids only, empty entries dropped. */
function cleanPins(v: unknown): SidebarData["pins"] {
  const pins: SidebarData["pins"] = {}
  if (!isRecord(v)) return pins
  for (const [projectId, byKind] of Object.entries(v)) {
    if (!isRecord(byKind)) continue
    const entry: Partial<Record<TabKindId, string[]>> = {}
    for (const kind of pinKinds()) {
      const ids = cleanIds(byKind[kind])
      if (ids.length) entry[kind] = ids
    }
    if (Object.keys(entry).length) pins[projectId] = entry
  }
  return pins
}

/** `pins` with `kind` of `projectId` set to `ids`, pruning emptied entries. */
function withPins(pins: SidebarData["pins"], projectId: string, kind: TabKindId, ids: string[]): SidebarData["pins"] {
  const { [projectId]: current, ...rest } = pins
  const { [kind]: _old, ...other } = current ?? {}
  const entry = ids.length ? { ...other, [kind]: ids } : other
  return Object.keys(entry).length ? { ...rest, [projectId]: entry } : rest
}

/** Keep what this build understands, default the rest, drop unknown fields. */
export function parseSidebarState(raw: unknown): SidebarData {
  const p = isRecord(raw) ? raw : {}
  return {
    sidebar: typeof p.sidebar === "boolean" ? p.sidebar : true,
    foldedCategories: cleanIds(p.foldedCategories),
    pins: cleanPins(p.pins),
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENTS_CAP),
  }
}

export const useSidebarState = create<SidebarState>()(
  persist(
    (set) => ({
      sidebar: true,
      foldedCategories: [],
      pins: {},
      recentProjects: [],

      toggleSidebar: () => set((s) => ({ sidebar: !s.sidebar })),
      setSidebar: (open) => set({ sidebar: open }),

      toggleCategory: (category) =>
        set((s) => ({
          foldedCategories: s.foldedCategories.includes(category)
            ? s.foldedCategories.filter((c) => c !== category)
            : [...s.foldedCategories, category],
        })),

      togglePin: (projectId, kind, id) =>
        set((s) => {
          const ids = s.pins[projectId]?.[kind] ?? []
          return {
            pins: withPins(s.pins, projectId, kind, ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id]),
          }
        }),

      prunePins: (projectId, kind, liveIds) =>
        set((s) => {
          const ids = s.pins[projectId]?.[kind]
          if (!ids) return s
          const kept = ids.filter((id) => liveIds.has(id))
          return kept.length === ids.length ? s : { pins: withPins(s.pins, projectId, kind, kept) }
        }),

      visitProject: (projectId) =>
        set((s) =>
          s.recentProjects[0] === projectId
            ? s
            : { recentProjects: [projectId, ...s.recentProjects.filter((id) => id !== projectId)].slice(0, RECENTS_CAP) },
        ),
    }),
    persisted<SidebarState, SidebarData>("pypsa-sidebar", parseSidebarState, (s) => ({
      sidebar: s.sidebar,
      foldedCategories: s.foldedCategories,
      pins: s.pins,
      recentProjects: s.recentProjects,
    })),
  ),
)
