/** The shell's state, persisted as one record under `pypsa-sidebar` except the palette flag. */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isRecord, persisted } from "@/lib/persisted"
import { KINDS, type TabKindId } from "@/workspace"

/** Recent-project list length. */
export const RECENTS_CAP = 5

/** Pins kept per project and kind; the oldest drops first. */
export const PINS_CAP = 20

export interface ShellState {
  /** Desktop sidebar expanded. The mobile sheet is transient provider state, not stored. */
  desktopExpanded: boolean
  /** Explorer kinds folded shut, global across projects. Empty means all open. */
  foldedKinds: TabKindId[]
  /** Per project id, per kind, pinned ids (a network's id is its record path). */
  pins: Record<string, Partial<Record<TabKindId, string[]>>>
  /** Visited projects, most recent first, capped at RECENTS_CAP. */
  recentProjects: string[]
  /** Command palette open flag. Never persisted. */
  paletteOpen: boolean
  setPaletteOpen: (open: boolean) => void
  setDesktopExpanded: (open: boolean) => void
  /** Fold or unfold one kind's explorer section for every project. */
  toggleFold: (kind: TabKindId) => void
  /** Pin or unpin; a pin past PINS_CAP drops the oldest. */
  togglePin: (projectId: string, kind: TabKindId, id: string) => void
  /** Strip a deleted id from one project's pins, or from every project's without `projectId`. */
  forgetPin: (kind: TabKindId, id: string, projectId?: string) => void
  /** Put a project at the head of recents, deduped and capped. */
  visitProject: (projectId: string) => void
}

type ShellData = Pick<ShellState, "desktopExpanded" | "foldedKinds" | "pins" | "recentProjects">

/** Pinnable kinds, read at hydration. */
const pinKinds = (): TabKindId[] =>
  Object.values(KINDS)
    .filter((k) => "explorer" in k)
    .map((k) => k.id)

/** String entries only, deduped, order preserved. */
const cleanIds = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((id): id is string => typeof id === "string"))] : []

/** Known kinds only, deduped, order preserved. */
const cleanKinds = (v: unknown): TabKindId[] => cleanIds(v).filter((id): id is TabKindId => id in KINDS)

/** Known kinds with string ids only, empty entries dropped. */
function cleanPins(v: unknown): ShellData["pins"] {
  const pins: ShellData["pins"] = {}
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
function withPins(pins: ShellData["pins"], projectId: string, kind: TabKindId, ids: string[]): ShellData["pins"] {
  const { [projectId]: current, ...rest } = pins
  const { [kind]: _old, ...other } = current ?? {}
  const entry = ids.length ? { ...other, [kind]: ids } : other
  return Object.keys(entry).length ? { ...rest, [projectId]: entry } : rest
}

/** Keep what this build understands, default the rest, drop unknown fields. */
export function parseShellState(raw: unknown): ShellData {
  const p = isRecord(raw) ? raw : {}
  return {
    desktopExpanded: typeof p.desktopExpanded === "boolean" ? p.desktopExpanded : true,
    foldedKinds: cleanKinds(p.foldedKinds),
    pins: cleanPins(p.pins),
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENTS_CAP),
  }
}

export const useShellStore = create<ShellState>()(
  persist(
    (set) => ({
      desktopExpanded: true,
      foldedKinds: [],
      pins: {},
      recentProjects: [],
      paletteOpen: false,

      setPaletteOpen: (open) => set({ paletteOpen: open }),
      setDesktopExpanded: (open) => set({ desktopExpanded: open }),

      toggleFold: (kind) =>
        set((s) => ({
          foldedKinds: s.foldedKinds.includes(kind) ? s.foldedKinds.filter((k) => k !== kind) : [...s.foldedKinds, kind],
        })),

      togglePin: (projectId, kind, id) =>
        set((s) => {
          const ids = s.pins[projectId]?.[kind] ?? []
          const next = ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id].slice(-PINS_CAP)
          return { pins: withPins(s.pins, projectId, kind, next) }
        }),

      forgetPin: (kind, id, projectId) =>
        set((s) => {
          let pins = s.pins
          for (const [pid, byKind] of Object.entries(s.pins)) {
            const ids = byKind[kind]
            if ((projectId !== undefined && pid !== projectId) || !ids?.includes(id)) continue
            pins = withPins(pins, pid, kind, ids.filter((x) => x !== id))
          }
          return pins === s.pins ? s : { pins }
        }),

      visitProject: (projectId) =>
        set((s) =>
          s.recentProjects[0] === projectId
            ? s
            : { recentProjects: [projectId, ...s.recentProjects.filter((id) => id !== projectId)].slice(0, RECENTS_CAP) },
        ),
    }),
    persisted<ShellState, ShellData>("pypsa-sidebar", parseShellState, (s) => ({
      desktopExpanded: s.desktopExpanded,
      foldedKinds: s.foldedKinds,
      pins: s.pins,
      recentProjects: s.recentProjects,
    })),
  ),
)
