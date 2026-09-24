/**
 * The workspace shell layout. Which panels are on screen, how wide each
 * resizable surface sits, which chat session each project was last on, and the
 * recently visited projects. One persisted record for the whole frame, so a
 * reload restores the workspace the user left rather than a default one.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"

export type LayoutPanel = "sidebar" | "chat"

/** Explorer sort order. Also the menu order. */
export type ExplorerSort = "name" | "newest" | "modified"

export const EXPLORER_SORT_LABEL: Record<ExplorerSort, string> = {
  name: "Name",
  newest: "Newest first",
  modified: "Recently modified",
}

/** Every explorer sort order, in menu order. Built from EXPLORER_SORT_LABEL so the two never drift. */
export const EXPLORER_SORTS = Object.keys(EXPLORER_SORT_LABEL) as ExplorerSort[]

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
  /** Explorer sort order, global across projects. */
  explorerSort: ExplorerSort
  /**
   * The last visited project, the freshest recents entry. The sidebar shows a
   * project's tree only on its URL, so this drives recency ordering, nothing more.
   */
  currentProjectId: string
  /** Per project id, the chat session last on screen there. */
  activeSessions: Record<string, string>
  /** Per project id, the open child (subagent) session, if any. Absent means the normal chat is on screen. */
  subagentSessions: Record<string, string>
  /** Per resizable surface id, its react-resizable-panels layout. Opaque to this store. */
  sizes: Record<string, unknown>
  toggle: (panel: LayoutPanel) => void
  show: (panel: LayoutPanel) => void
  /** Make a project current, demoting the previous current to the front of recents. */
  visitProject: (projectId: string) => void
  /** Fold or unfold an explorer category (Networks/Reports) for every project. */
  toggleCategory: (category: string) => void
  setExplorerSort: (sort: ExplorerSort) => void
  /** null forgets the project's session. Also clears the project's open child pointer. */
  setActiveSession: (projectId: string, sessionId: string | null) => void
  /** Open a child session, overwriting any pointer already there. */
  openSubagent: (projectId: string, sessionId: string) => void
  /** Return to the normal chat for the project. */
  closeSubagent: (projectId: string) => void
  setSizes: (surface: string, layout: unknown) => void
}

/** The persisted half. Actions never reach storage. */
type LayoutData = Pick<
  WorkspaceLayoutState,
  | "sidebar"
  | "chat"
  | "recentProjects"
  | "foldedCategories"
  | "explorerSort"
  | "currentProjectId"
  | "activeSessions"
  | "subagentSessions"
  | "sizes"
>

const DEFAULTS: LayoutData = {
  sidebar: true,
  chat: true,
  recentProjects: [],
  foldedCategories: [],
  explorerSort: "newest",
  currentProjectId: "",
  activeSessions: {},
  subagentSessions: {},
  sizes: {},
}

const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v)

/** String entries only, deduped, order preserved. */
const cleanIds = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((id): id is string => typeof id === "string"))] : []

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
  const subagentSessions: Record<string, string> = {}
  if (isRecord(p.subagentSessions)) {
    for (const [projectId, sessionId] of Object.entries(p.subagentSessions)) {
      if (typeof sessionId === "string" && sessionId) subagentSessions[projectId] = sessionId
    }
  }
  return {
    sidebar: typeof p.sidebar === "boolean" ? p.sidebar : DEFAULTS.sidebar,
    chat: typeof p.chat === "boolean" ? p.chat : DEFAULTS.chat,
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENT_CAP),
    foldedCategories: cleanIds(p.foldedCategories),
    explorerSort: EXPLORER_SORTS.includes(p.explorerSort as ExplorerSort)
      ? (p.explorerSort as ExplorerSort)
      : DEFAULTS.explorerSort,
    currentProjectId: typeof p.currentProjectId === "string" ? p.currentProjectId : "",
    activeSessions,
    subagentSessions,
    sizes: isRecord(p.sizes) ? p.sizes : {},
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
          const hadSubagent = projectId in s.subagentSessions
          const { [projectId]: _closed, ...subagentSessions } = s.subagentSessions
          if (sessionId)
            return {
              activeSessions: { ...s.activeSessions, [projectId]: sessionId },
              ...(hadSubagent ? { subagentSessions } : {}),
            }
          if (!(projectId in s.activeSessions)) return hadSubagent ? { subagentSessions } : s
          const { [projectId]: _gone, ...activeSessions } = s.activeSessions
          return { activeSessions, ...(hadSubagent ? { subagentSessions } : {}) }
        }),

      openSubagent: (projectId, sessionId) =>
        set((s) => ({ subagentSessions: { ...s.subagentSessions, [projectId]: sessionId } })),

      closeSubagent: (projectId) =>
        set((s) => {
          if (!(projectId in s.subagentSessions)) return s
          const { [projectId]: _gone, ...subagentSessions } = s.subagentSessions
          return { subagentSessions }
        }),

      setSizes: (surface, layout) => set((s) => ({ sizes: { ...s.sizes, [surface]: layout } })),

      setExplorerSort: (sort) => set({ explorerSort: sort }),
    }),
    {
      name: "pypsa-workspace-layout",
      partialize: ({
        sidebar,
        chat,
        recentProjects,
        foldedCategories,
        explorerSort,
        currentProjectId,
        activeSessions,
        subagentSessions,
        sizes,
      }) => ({
        sidebar,
        chat,
        recentProjects,
        foldedCategories,
        explorerSort,
        currentProjectId,
        activeSessions,
        subagentSessions,
        sizes,
      }),
      merge: (persisted, current) => ({ ...current, ...mergePersistedLayout(persisted) }),
    },
  ),
)
