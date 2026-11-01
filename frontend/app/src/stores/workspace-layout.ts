/**
 * The workspace shell layout. Which panels are on screen, how wide each
 * resizable surface sits, which chat session each project was last on, and the
 * recently visited projects. One persisted record for the whole frame, so a
 * reload restores the workspace the user left rather than a default one.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { isMobileViewport } from "@/hooks/use-mobile"
import { isRecord, persisted } from "@/lib/persisted"
import { KINDS, type TabKindId } from "@/workspace"
import { useMobileView } from "./mobile-view"

export type LayoutPanel = "sidebar" | "chat"

/** Recent-project list length. */
const RECENT_CAP = 5

export interface WorkspaceLayoutState {
  /** true means the sidebar is expanded. */
  sidebar: boolean
  chat: boolean
  /** Projects visited before the current one, recent-first, capped at RECENT_CAP. */
  recentProjects: string[]
  /** Explorer category names folded shut, global across projects. Empty means all open. */
  foldedCategories: string[]
  /**
   * The last visited project, the freshest recents entry. The sidebar shows a
   * project's tree only on its URL, so this drives recency ordering, nothing more.
   */
  currentProjectId: string
  /** Per project id, the chat session last on screen there. */
  activeSessions: Record<string, string>
  /** Per resizable surface id, its react-resizable-panels layout. Opaque to this store. */
  sizes: Record<string, unknown>
  /** Per project id, per kind, pinned ids (a network's id is its record path). Persisted. */
  pins: Record<string, Partial<Record<TabKindId, string[]>>>
  toggle: (panel: LayoutPanel) => void
  show: (panel: LayoutPanel) => void
  /** Make a project current, demoting the previous current to the front of recents. */
  visitProject: (projectId: string) => void
  /** Fold or unfold an explorer category (Networks/Reports) for every project. */
  toggleCategory: (category: string) => void
  /** null forgets the project's session. */
  setActiveSession: (projectId: string, sessionId: string | null) => void
  setSizes: (surface: string, layout: unknown) => void
  togglePin: (projectId: string, kind: TabKindId, id: string) => void
  /** Drop pinned ids of `kind` not in `liveIds`. No-op (same state object) when nothing changes. */
  prunePins: (projectId: string, kind: TabKindId, liveIds: ReadonlySet<string>) => void
}

/** The persisted half. Actions never reach storage. */
type LayoutData = Pick<
  WorkspaceLayoutState,
  "sidebar" | "chat" | "recentProjects" | "foldedCategories" | "currentProjectId" | "activeSessions" | "sizes" | "pins"
>

const DEFAULTS: LayoutData = {
  sidebar: true,
  chat: true,
  recentProjects: [],
  foldedCategories: [],
  currentProjectId: "",
  activeSessions: {},
  sizes: {},
  pins: {},
}

/** Read at hydration: entering through `kinds.ts` reaches this store (via queries -> barrel -> UrlSync) before `KINDS` exists. */
const pinKinds = (): TabKindId[] =>
  Object.values(KINDS)
    .filter((k) => k.pins)
    .map((k) => k.id)

/** String entries only, deduped, order preserved. */
const cleanIds = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((id): id is string => typeof id === "string"))] : []

/** Known kinds with string ids only, empty entries dropped. */
function cleanPins(v: unknown): LayoutData["pins"] {
  const pins: LayoutData["pins"] = {}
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
function withPins(pins: LayoutData["pins"], projectId: string, kind: TabKindId, ids: string[]): LayoutData["pins"] {
  const { [projectId]: current, ...rest } = pins
  const { [kind]: _old, ...other } = current ?? {}
  const entry = ids.length ? { ...other, [kind]: ids } : other
  return Object.keys(entry).length ? { ...rest, [projectId]: entry } : rest
}

/**
 * Rebuild a persisted payload into something this build understands. A layout is
 * cheap to lose and expensive to crash on, so every field that fails its type
 * check falls back to its default and unknown fields are dropped.
 */
export function mergePersistedLayout(persisted: unknown): LayoutData {
  const p = isRecord(persisted) ? persisted : {}
  const activeSessions: Record<string, string> = {}
  if (isRecord(p.activeSessions)) {
    for (const [projectId, sessionId] of Object.entries(p.activeSessions)) {
      if (typeof sessionId === "string" && sessionId) activeSessions[projectId] = sessionId
    }
  }
  return {
    sidebar: typeof p.sidebar === "boolean" ? p.sidebar : DEFAULTS.sidebar,
    chat: typeof p.chat === "boolean" ? p.chat : DEFAULTS.chat,
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENT_CAP),
    foldedCategories: cleanIds(p.foldedCategories),
    currentProjectId: typeof p.currentProjectId === "string" ? p.currentProjectId : "",
    activeSessions,
    sizes: isRecord(p.sizes) ? p.sizes : {},
    pins: cleanPins(p.pins),
  }
}

export const useWorkspaceLayout = create<WorkspaceLayoutState>()(
  persist(
    (set) => ({
      ...DEFAULTS,

      toggle: (panel) => set((s) => ({ [panel]: !s[panel] })),
      show: (panel) => set({ [panel]: true }),

      visitProject: (projectId) =>
        set((s) => {
          if (s.currentProjectId === projectId) return s
          const prev = s.currentProjectId
          return {
            currentProjectId: projectId,
            recentProjects: [
              ...(prev ? [prev] : []),
              ...s.recentProjects.filter((id) => id !== projectId && id !== prev),
            ].slice(0, RECENT_CAP),
          }
        }),

      toggleCategory: (category) =>
        set((s) => ({
          foldedCategories: s.foldedCategories.includes(category)
            ? s.foldedCategories.filter((c) => c !== category)
            : [...s.foldedCategories, category],
        })),

      setActiveSession: (projectId, sessionId) =>
        set((s) => {
          if (sessionId) return { activeSessions: { ...s.activeSessions, [projectId]: sessionId } }
          if (!(projectId in s.activeSessions)) return s
          const { [projectId]: _gone, ...activeSessions } = s.activeSessions
          return { activeSessions }
        }),

      setSizes: (surface, layout) => set((s) => ({ sizes: { ...s.sizes, [surface]: layout } })),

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
    }),
    persisted<WorkspaceLayoutState, LayoutData>("pypsa-workspace-layout", mergePersistedLayout, (s) => ({
      sidebar: s.sidebar,
      chat: s.chat,
      recentProjects: s.recentProjects,
      foldedCategories: s.foldedCategories,
      currentProjectId: s.currentProjectId,
      activeSessions: s.activeSessions,
      sizes: s.sizes,
      pins: s.pins,
    })),
  ),
)

/**
 * Show the chat on whichever surface the viewport uses, the mobile view below
 * md, the persisted desktop panel above. The one entry for non-hook chat-show
 * intents (palette, new-chat, run links), so none of them can write the
 * desktop preference on mobile.
 */
export function showChat(): void {
  if (isMobileViewport()) useMobileView.setState({ view: "chat" })
  else useWorkspaceLayout.getState().show("chat")
}

/** Toggle likewise, the non-hook counterpart of the header toggle. */
export function toggleChat(): void {
  if (isMobileViewport()) useMobileView.getState().toggle()
  else useWorkspaceLayout.getState().toggle("chat")
}
