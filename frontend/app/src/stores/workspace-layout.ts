/**
 * The workspace shell layout. Which panels are on screen, how wide each
 * resizable surface sits, which chat session each project was last on, and the
 * recently visited projects. One persisted record for the whole frame, so a
 * reload restores the workspace the user left rather than a default one.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"

export type LayoutPanel = "sidebar" | "chat"

/** Recent-project list length. */
const RECENT_CAP = 5

export interface WorkspaceLayoutState {
  /** true means the sidebar is expanded. */
  sidebar: boolean
  chat: boolean
  /** Projects visited before the current one, recent-first, capped at RECENT_CAP. */
  recentProjects: string[]
  /** Tree category names folded shut, global across projects. Empty means all open. */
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
  /** Per project id, the expanded workdir directory paths. Session only, never persisted. */
  openDirs: Record<string, string[]>
  toggle: (panel: LayoutPanel) => void
  show: (panel: LayoutPanel) => void
  /** Make a project current, demoting the previous current to the front of recents. */
  visitProject: (projectId: string) => void
  /** Fold or unfold a tree category (Networks/Reports/Runs) for every project. */
  toggleCategory: (category: string) => void
  /** Expand or collapse one workdir directory of a project's tree. */
  toggleDir: (projectId: string, path: string) => void
  /** null forgets the project's session. */
  setActiveSession: (projectId: string, sessionId: string | null) => void
  setSizes: (surface: string, layout: unknown) => void
}

/** The persisted half. Actions never reach storage. */
type LayoutData = Pick<
  WorkspaceLayoutState,
  "sidebar" | "chat" | "recentProjects" | "foldedCategories" | "currentProjectId" | "activeSessions" | "sizes"
>

const DEFAULTS: LayoutData = {
  sidebar: true,
  chat: true,
  recentProjects: [],
  foldedCategories: [],
  currentProjectId: "",
  activeSessions: {},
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
  return {
    sidebar: typeof p.sidebar === "boolean" ? p.sidebar : DEFAULTS.sidebar,
    chat: typeof p.chat === "boolean" ? p.chat : DEFAULTS.chat,
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENT_CAP),
    foldedCategories: cleanIds(p.foldedCategories),
    currentProjectId: typeof p.currentProjectId === "string" ? p.currentProjectId : "",
    activeSessions,
    sizes: isRecord(p.sizes) ? p.sizes : {},
  }
}

export const useWorkspaceLayout = create<WorkspaceLayoutState>()(
  persist(
    (set) => ({
      ...DEFAULTS,
      openDirs: {},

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

      toggleDir: (projectId, path) =>
        set((s) => {
          const open = s.openDirs[projectId] ?? []
          return {
            openDirs: {
              ...s.openDirs,
              [projectId]: open.includes(path) ? open.filter((p) => p !== path) : [...open, path],
            },
          }
        }),

      setActiveSession: (projectId, sessionId) =>
        set((s) => {
          if (sessionId) return { activeSessions: { ...s.activeSessions, [projectId]: sessionId } }
          if (!(projectId in s.activeSessions)) return s
          const { [projectId]: _gone, ...activeSessions } = s.activeSessions
          return { activeSessions }
        }),

      setSizes: (surface, layout) => set((s) => ({ sizes: { ...s.sizes, [surface]: layout } })),
    }),
    {
      name: "pypsa-workspace-layout",
      partialize: ({ sidebar, chat, recentProjects, foldedCategories, currentProjectId, activeSessions, sizes }) => ({
        sidebar,
        chat,
        recentProjects,
        foldedCategories,
        currentProjectId,
        activeSessions,
        sizes,
      }),
      merge: (persisted, current) => ({ ...current, ...mergePersistedLayout(persisted) }),
    },
  ),
)
