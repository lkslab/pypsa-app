/**
 * The workspace shell layout. Which panels are on screen, how wide each
 * resizable surface sits, which chat session each project was last on, and the
 * recently visited projects. One persisted record for the whole frame, so a
 * reload restores the workspace the user left rather than a default one.
 */
import { create } from "zustand"
import { persist } from "zustand/middleware"

export type LayoutPanel = "sidebar" | "chat" | "runs"

/** Recent-project list length. */
const RECENT_CAP = 5

/**
 * Per-project cap on the pane's own opened/dismissed history. Every closed
 * terminal run id is appended and would otherwise persist forever; this
 * bounds a long-lived project's entry in storage the same way RECENT_CAP
 * bounds recentProjects. Oldest ids fall off first.
 */
const PANE_HISTORY_CAP = 50

/**
 * A project's dockable runs pane, which tab is active, which runs were
 * explicitly opened into it, and which were explicitly dismissed. `paneTabs`
 * (features/runs/pane-model.ts) turns this plus the live run list into the
 * ordered tab strip, while this store only remembers the viewer's own choices.
 */
export interface PaneRuns {
  active: string | null
  opened: string[]
  dismissed: string[]
}

/** A project with no pane state of its own yet — exported so callers reading
 *  (never writing) `paneRuns` share this identity rather than each declaring
 *  their own equivalent fallback. */
export const EMPTY_PANE_RUNS: PaneRuns = { active: null, opened: [], dismissed: [] }

export interface WorkspaceLayoutState {
  /** true means the sidebar is expanded. */
  sidebar: boolean
  chat: boolean
  /** true means the runs pane is docked under the editor. */
  runs: boolean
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
  /** Per project id, the open child (subagent) session, if any. Absent means the normal chat is on screen. */
  subagentSessions: Record<string, string>
  /** Per project id, the runs pane's own tab state. */
  paneRuns: Record<string, PaneRuns>
  /** Per resizable surface id, its react-resizable-panels layout. Opaque to this store. */
  sizes: Record<string, unknown>
  toggle: (panel: LayoutPanel) => void
  show: (panel: LayoutPanel) => void
  /** Make a project current, demoting the previous current to the front of recents. */
  visitProject: (projectId: string) => void
  /** Fold or unfold an explorer category (Networks/Runs/Reports) for every project. */
  toggleCategory: (category: string) => void
  /** null forgets the project's session. Also clears the project's open child pointer. */
  setActiveSession: (projectId: string, sessionId: string | null) => void
  /** Open a child session, overwriting any pointer already there. */
  openSubagent: (projectId: string, sessionId: string) => void
  /** Return to the normal chat for the project. */
  closeSubagent: (projectId: string) => void
  setSizes: (surface: string, layout: unknown) => void
  /** Opens (or refocuses) a run's tab in the project's runs pane, and shows the panel. */
  openRunInPane: (projectId: string, runId: string) => void
  /** Dismisses a run's tab. If it was active, the active pointer moves to a neighbour. */
  closePaneRun: (projectId: string, runId: string) => void
  /** Makes a run's tab the active one, without touching opened/dismissed. */
  setPaneActive: (projectId: string, runId: string) => void
}

/** The persisted half. Actions never reach storage. */
type LayoutData = Pick<
  WorkspaceLayoutState,
  | "sidebar"
  | "chat"
  | "runs"
  | "recentProjects"
  | "foldedCategories"
  | "currentProjectId"
  | "activeSessions"
  | "subagentSessions"
  | "paneRuns"
  | "sizes"
>

const DEFAULTS: LayoutData = {
  sidebar: true,
  chat: true,
  runs: false,
  recentProjects: [],
  foldedCategories: [],
  currentProjectId: "",
  activeSessions: {},
  subagentSessions: {},
  paneRuns: {},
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
  const paneRuns: Record<string, PaneRuns> = {}
  if (isRecord(p.paneRuns)) {
    for (const [projectId, entry] of Object.entries(p.paneRuns)) {
      if (!isRecord(entry)) continue
      paneRuns[projectId] = {
        active: typeof entry.active === "string" ? entry.active : null,
        opened: cleanIds(entry.opened).slice(-PANE_HISTORY_CAP),
        dismissed: cleanIds(entry.dismissed).slice(-PANE_HISTORY_CAP),
      }
    }
  }
  return {
    sidebar: typeof p.sidebar === "boolean" ? p.sidebar : DEFAULTS.sidebar,
    chat: typeof p.chat === "boolean" ? p.chat : DEFAULTS.chat,
    runs: typeof p.runs === "boolean" ? p.runs : DEFAULTS.runs,
    recentProjects: cleanIds(p.recentProjects).slice(0, RECENT_CAP),
    foldedCategories: cleanIds(p.foldedCategories),
    currentProjectId: typeof p.currentProjectId === "string" ? p.currentProjectId : "",
    activeSessions,
    subagentSessions,
    paneRuns,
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

      openRunInPane: (projectId, runId) =>
        set((s) => {
          const cur = s.paneRuns[projectId] ?? EMPTY_PANE_RUNS
          const opened = (cur.opened.includes(runId) ? cur.opened : [...cur.opened, runId]).slice(
            -PANE_HISTORY_CAP,
          )
          const dismissed = cur.dismissed.filter((id) => id !== runId)
          return {
            paneRuns: { ...s.paneRuns, [projectId]: { active: runId, opened, dismissed } },
            runs: true,
          }
        }),

      closePaneRun: (projectId, runId) =>
        set((s) => {
          // A tab the pane shows because it is live or the newest of its config
          // was never opened explicitly, so this project may have no entry yet.
          // Dismissing it still has to stick.
          const cur = s.paneRuns[projectId] ?? EMPTY_PANE_RUNS
          const dismissed = (
            cur.dismissed.includes(runId) ? cur.dismissed : [...cur.dismissed, runId]
          ).slice(-PANE_HISTORY_CAP)
          const idx = cur.opened.indexOf(runId)
          const opened = cur.opened.filter((id) => id !== runId)
          // A closed active tab hands off to its neighbour, the item that took
          // its slot, or the one before it if it was last.
          const active = cur.active !== runId ? cur.active : (opened[idx] ?? opened[idx - 1] ?? null)
          return { paneRuns: { ...s.paneRuns, [projectId]: { active, opened, dismissed } } }
        }),

      setPaneActive: (projectId, runId) =>
        set((s) => ({
          paneRuns: {
            ...s.paneRuns,
            [projectId]: { ...(s.paneRuns[projectId] ?? EMPTY_PANE_RUNS), active: runId },
          },
        })),
    }),
    {
      name: "pypsa-workspace-layout",
      partialize: ({
        sidebar,
        chat,
        runs,
        recentProjects,
        foldedCategories,
        currentProjectId,
        activeSessions,
        subagentSessions,
        paneRuns,
        sizes,
      }) => ({
        sidebar,
        chat,
        runs,
        recentProjects,
        foldedCategories,
        currentProjectId,
        activeSessions,
        subagentSessions,
        paneRuns,
        sizes,
      }),
      merge: (persisted, current) => ({ ...current, ...mergePersistedLayout(persisted) }),
    },
  ),
)

/** Opens a run's tab in its project's runs pane. A standalone export, so a row
 *  that only needs to fire the action does not have to pull in the hook. */
export const openRunInPane = (projectId: string, runId: string) =>
  useWorkspaceLayout.getState().openRunInPane(projectId, runId)
