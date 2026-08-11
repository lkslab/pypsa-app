import { create } from "zustand"
import { persist } from "zustand/middleware"
import { DOCK_IDS, TOOL_DEFAULT_DOCK, TOOL_IDS, type DockId, type ToolId } from "@/tools/types"

export interface DockState {
  tools: ToolId[]
  active: ToolId | null
  open: boolean
}

export type Docks = Record<DockId, DockState>

interface DockStore {
  docks: Docks
  /** Move a tool to a dock at an index (append by default), activating it and opening the dock. */
  moveTool: (id: ToolId, dock: DockId, index?: number) => void
  /** Every "show me X" callsite goes through here, wherever X currently lives. */
  revealTool: (id: ToolId) => void
  setDockOpen: (dock: DockId, open: boolean) => void
  setActive: (dock: DockId, id: ToolId) => void
}

/** Mirrors the pre-dock defaults: networks on the left, panels closed. */
function defaultDocks(): Docks {
  return {
    left: { tools: ["outline", "networks"], active: "networks", open: true },
    bottom: { tools: ["tasks", "runs"], active: "tasks", open: false },
    right: { tools: ["inspector", "assistant"], active: "inspector", open: false },
  }
}

/**
 * Every registry tool ends up in exactly one dock, and every dock's active tool is
 * one it actually holds. Runs on every rehydrate, so tools added or removed later
 * need no migration.
 */
export function normalize(docks: Partial<Docks> | undefined): Docks {
  const known = new Set<string>(TOOL_IDS)
  const seen = new Set<ToolId>()
  const result = {} as Docks

  for (const dock of DOCK_IDS) {
    const stored = docks?.[dock]
    const tools: ToolId[] = []
    for (const id of Array.isArray(stored?.tools) ? stored.tools : []) {
      if (!known.has(id) || seen.has(id)) continue
      seen.add(id)
      tools.push(id)
    }
    result[dock] = {
      tools,
      active: stored?.active ?? null,
      open: typeof stored?.open === "boolean" ? stored.open : defaultDocks()[dock].open,
    }
  }

  for (const id of TOOL_IDS) {
    if (!seen.has(id)) result[TOOL_DEFAULT_DOCK[id]].tools.push(id)
  }

  for (const dock of DOCK_IDS) {
    const state = result[dock]
    if (!state.active || !state.tools.includes(state.active)) state.active = state.tools[0] ?? null
  }

  return result
}

/** The pre-dock shell's persisted shape, kept only so the seed below can read it. */
interface LegacyShell {
  viewlet?: ToolId
  leftOpen?: boolean
  panelTab?: ToolId
  bottomOpen?: boolean
  rightOpen?: boolean
}

interface LegacyWorkspace {
  rightTab?: string
}

/** Carry over the pre-dock layout once, so an upgrade doesn't reset open panels. */
function seedFromLegacy(): Partial<Docks> | undefined {
  try {
    const shellRaw = localStorage.getItem("pypsa-shell")
    const workspaceRaw = localStorage.getItem("pypsa-workspace")
    if (!shellRaw && !workspaceRaw) return undefined

    // Cast once at the boundary, like normalize() and merge() below; normalize()
    // is what repairs anything these fields turn out not to be.
    const shell: LegacyShell = (shellRaw ? JSON.parse(shellRaw).state : null) ?? {}
    const workspace: LegacyWorkspace = (workspaceRaw ? JSON.parse(workspaceRaw).state : null) ?? {}
    const base = defaultDocks()

    return {
      left: { ...base.left, active: shell.viewlet ?? base.left.active, open: shell.leftOpen ?? base.left.open },
      bottom: { ...base.bottom, active: shell.panelTab ?? base.bottom.active, open: shell.bottomOpen ?? base.bottom.open },
      right: {
        ...base.right,
        active: workspace.rightTab === "ai" ? "assistant" : "inspector",
        open: shell.rightOpen ?? base.right.open,
      },
    }
  } catch {
    return undefined
  }
}

/** Which tool sits where — the one place the shell asks about layout. */
export const useDockStore = create<DockStore>()(
  persist(
    (set) => ({
      docks: defaultDocks(),

      moveTool: (id, dock, index) =>
        set((s) => {
          const docks = {} as Docks
          for (const d of DOCK_IDS) {
            const state = s.docks[d]
            const tools = state.tools.filter((t) => t !== id)
            if (d === dock) tools.splice(Math.min(index ?? tools.length, tools.length), 0, id)
            docks[d] = {
              ...state,
              tools,
              active: d === dock ? id : state.active === id ? (tools[0] ?? null) : state.active,
              open: d === dock ? true : state.open,
            }
          }
          return { docks }
        }),

      revealTool: (id) =>
        set((s) => {
          const dock = DOCK_IDS.find((d) => s.docks[d].tools.includes(id))
          if (!dock) return s
          return { docks: { ...s.docks, [dock]: { ...s.docks[dock], active: id, open: true } } }
        }),

      setDockOpen: (dock, open) =>
        set((s) => ({ docks: { ...s.docks, [dock]: { ...s.docks[dock], open } } })),

      setActive: (dock, id) =>
        set((s) =>
          s.docks[dock].tools.includes(id)
            ? { docks: { ...s.docks, [dock]: { ...s.docks[dock], active: id } } }
            : s,
        ),
    }),
    {
      name: "pypsa-docks",
      version: 1,
      merge: (persisted, current) => {
        const stored = (persisted as { docks?: Partial<Docks> } | undefined)?.docks
        // Without a starting point, normalize() would place tools in declaration
        // order and pick the first as active — the defaults say which tool leads.
        return { ...current, docks: normalize(stored ?? seedFromLegacy() ?? defaultDocks()) }
      },
    },
  ),
)

export const revealTool = (id: ToolId) => useDockStore.getState().revealTool(id)

/** Which dock currently holds a tool — for menus that offer the other two. */
export function dockOfTool(id: ToolId): DockId | undefined {
  const { docks } = useDockStore.getState()
  return DOCK_IDS.find((d) => docks[d].tools.includes(id))
}
