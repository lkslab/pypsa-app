import {
  ArrowLeftToLine,
  ArrowRightLeft,
  ArrowRightToLine,
  Columns2,
  FileText,
  Map as MapIcon,
  Monitor,
  Moon,
  Network,
  PanelBottom,
  PanelLeft,
  PanelRight,
  Play,
  Settings,
  Shield,
  Sun,
  Table2,
  Upload,
  X,
  type LucideIcon,
} from "lucide-react"
import { createReport } from "@/features/reports/create"
import { KEYS } from "@/lib/keys"
import { requestCloseTab } from "@/stores/close-guard"
import { showDialog } from "@/stores/dialogs"
import {
  activeEntry,
  focusedGroup,
  openTab,
  projectLocation,
  setFocusedTabState,
  useTabStore,
  type WorkspaceView,
} from "@/stores/tabs"
import { useThemeStore } from "@/stores/theme"
import { dockOfTool, useDockStore } from "@/stores/docks"
import { ASSISTANT_ENABLED, TOOLS, isToolEnabled, toggleDock } from "@/tools/registry"
import { DOCK_IDS, DOCK_LABELS, type ToolCtx } from "@/tools/types"

export interface CommandCtx {
  /** Set when the focused workspace tab is a network. */
  networkId?: string
  runsEnabled?: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister?: boolean
  /** Demo deployments refuse every write, so the commands that write are disabled. */
  readOnly?: boolean
  /** Route navigation, supplied by the palette (commands have no hook scope). */
  navigate: (to: string) => void
}

const setView = (view: WorkspaceView) => setFocusedTabState({ view })

/** The focused group and its active tab — what the Editor commands act on. */
const focusedTab = () => {
  const s = useTabStore.getState()
  const group = focusedGroup(s)
  return { s, group, entry: activeEntry(group) }
}

const moveFocusedTab = (delta: number) => {
  const { s, group, entry } = focusedTab()
  if (!entry) return
  const index = group.entries.findIndex((e) => e.key === entry.key)
  const to = index + delta
  if (to < 0 || to >= group.entries.length) return
  s.moveTab({ groupId: group.id, key: entry.key }, { groupId: group.id, index: to })
}

export interface Command {
  id: string
  label: string
  group: string
  icon?: LucideIcon
  shortcut?: string
  /**
   * Not a pure function of ctx: the Editor predicates read live tab-store state,
   * which is why CommandPalette rebuilds the list every render instead of caching it.
   */
  enabled?: (ctx: CommandCtx) => boolean
  run: (ctx: CommandCtx) => void
}

const inWorkspace = (ctx: CommandCtx) => !!ctx.networkId

const toolCtx = (ctx: CommandCtx): ToolCtx => ({
  runsEnabled: !!ctx.runsEnabled,
  assistantEnabled: ASSISTANT_ENABLED,
})

/** Static commands. Later features append here; the palette component never changes. */
export const commands: Command[] = [
  {
    id: "create.network",
    label: "Upload network",
    group: "Create",
    icon: Upload,
    enabled: (c) => !c.readOnly,
    run: () => showDialog({ kind: "uploadNetwork" }),
  },
  {
    id: "create.run",
    label: "New run",
    group: "Create",
    icon: Play,
    enabled: (c) => !!c.runsEnabled && !c.readOnly,
    run: () => showDialog({ kind: "newRun" }),
  },

  {
    id: "create.report",
    label: "New report",
    group: "Create",
    icon: FileText,
    enabled: (c) => !c.readOnly,
    run: (c) =>
      void createReport(c.networkId ? [c.networkId] : []).then((report) => {
        if (!report) return
        // Next to a network the report opens as a workspace tab for side-by-side
        // authoring; anywhere else it opens as its own page.
        if (c.networkId) openTab({ kind: "report", reportId: report.id })
        else c.navigate(`/reports/${report.id}`)
      }),
  },

  { id: "nav.networks", label: "Networks", group: "Navigation", icon: Network, run: (c) => c.navigate("/networks") },
  { id: "nav.reports", label: "Reports", group: "Navigation", icon: FileText, run: (c) => c.navigate("/reports") },
  {
    id: "nav.runs",
    label: "Runs",
    group: "Navigation",
    icon: Play,
    enabled: (c) => !!c.runsEnabled,
    run: (c) => c.navigate("/runs"),
  },
  {
    id: "nav.workspace",
    label: "Workspace",
    group: "Navigation",
    icon: Columns2,
    run: (c) => c.navigate("/workspace"),
  },
  { id: "nav.settings", label: "Settings", group: "Navigation", icon: Settings, run: (c) => c.navigate("/settings") },
  {
    id: "nav.admin",
    label: "Administration",
    group: "Navigation",
    icon: Shield,
    enabled: (c) => !!c.canAdminister,
    run: (c) => c.navigate("/admin/users"),
  },

  { id: "view.map", label: "Map", group: "View", icon: MapIcon, enabled: inWorkspace, run: () => setView("map") },
  {
    id: "view.tables",
    label: "Tables",
    group: "View",
    icon: Table2,
    enabled: inWorkspace,
    run: () => setView("tables"),
  },
  {
    id: "editor.close",
    label: "Close Editor",
    group: "Editor",
    icon: X,
    enabled: () => !!focusedTab().entry,
    run: () => {
      const { group, entry } = focusedTab()
      if (entry) requestCloseTab(group.id, entry.key)
    },
  },
  {
    id: "editor.moveLeft",
    label: "Move Editor Left",
    group: "Editor",
    icon: ArrowLeftToLine,
    enabled: () => {
      const { group, entry } = focusedTab()
      return !!entry && group.entries.findIndex((e) => e.key === entry.key) > 0
    },
    run: () => moveFocusedTab(-1),
  },
  {
    id: "editor.moveRight",
    label: "Move Editor Right",
    group: "Editor",
    icon: ArrowRightToLine,
    enabled: () => {
      const { group, entry } = focusedTab()
      return !!entry && group.entries.findIndex((e) => e.key === entry.key) < group.entries.length - 1
    },
    run: () => moveFocusedTab(1),
  },
  {
    id: "editor.splitRight",
    label: "Split Editor Right",
    group: "Editor",
    icon: Columns2,
    enabled: () => !!focusedTab().entry,
    run: () => {
      const { s, group, entry } = focusedTab()
      if (entry) s.splitRight(group.id, entry.key)
    },
  },
  {
    id: "editor.moveToOtherGroup",
    label: "Move Editor to Other Group",
    group: "Editor",
    icon: ArrowRightLeft,
    enabled: () => {
      const { s, group, entry } = focusedTab()
      return !!entry && (s.groups.length > 1 || group.entries.length > 1)
    },
    run: () => {
      const { s, group, entry } = focusedTab()
      if (entry) s.moveToOtherGroup(group.id, entry.key)
    },
  },
  {
    id: "editor.focusOtherGroup",
    label: "Focus Other Editor Group",
    group: "Editor",
    icon: Columns2,
    enabled: () => useTabStore.getState().groups.length > 1,
    run: () => {
      const s = useTabStore.getState()
      const other = s.groups.find((g) => g.id !== s.focusedGroupId)
      if (other) s.focusGroup(other.id)
    },
  },
  {
    id: "panel.left",
    label: "Toggle primary side bar",
    group: "View",
    icon: PanelLeft,
    shortcut: KEYS.left,
    run: (c) => toggleDock("left", toolCtx(c)),
  },
  {
    id: "panel.bottom",
    label: "Toggle panel",
    group: "View",
    icon: PanelBottom,
    shortcut: KEYS.bottom,
    run: (c) => toggleDock("bottom", toolCtx(c)),
  },
  {
    id: "panel.right",
    label: "Toggle secondary side bar",
    group: "View",
    icon: PanelRight,
    shortcut: KEYS.right,
    run: (c) => toggleDock("right", toolCtx(c)),
  },

  // Focusing and moving tools comes from the registry, so a new tool is palette-
  // reachable the moment it is declared.
  ...TOOLS.map(
    (tool): Command => ({
      id: `tool.focus.${tool.id}`,
      label: `Focus ${tool.title}`,
      group: "View",
      icon: tool.icon,
      enabled: (c) => isToolEnabled(tool, toolCtx(c)),
      run: () => useDockStore.getState().revealTool(tool.id),
    }),
  ),
  ...TOOLS.flatMap((tool) =>
    DOCK_IDS.map(
      (dock): Command => ({
        id: `tool.move.${tool.id}.${dock}`,
        label: `Move ${tool.title} to ${DOCK_LABELS[dock].toLowerCase()}`,
        group: "Move tool",
        icon: tool.icon,
        enabled: (c) => isToolEnabled(tool, toolCtx(c)) && dockOfTool(tool.id) !== dock,
        run: () => useDockStore.getState().moveTool(tool.id, dock),
      }),
    ),
  ),

  {
    id: "theme.toggle",
    label: "Toggle dark mode",
    group: "Theme",
    icon: Moon,
    run: () => {
      const { isDark, setTheme } = useThemeStore.getState()
      setTheme(isDark ? "light" : "dark")
    },
  },
  {
    id: "theme.light",
    label: "Theme: Light",
    group: "Theme",
    icon: Sun,
    run: () => useThemeStore.getState().setTheme("light"),
  },
  {
    id: "theme.dark",
    label: "Theme: Dark",
    group: "Theme",
    icon: Moon,
    run: () => useThemeStore.getState().setTheme("dark"),
  },
  {
    id: "theme.system",
    label: "Theme: System",
    group: "Theme",
    icon: Monitor,
    run: () => useThemeStore.getState().setTheme("system"),
  },
]

export function networkCommands(networks: { id: string; name?: string | null; filename: string }[]): Command[] {
  return networks.map((n) => ({
    id: `network.${n.id}`,
    label: n.name || n.filename,
    group: "Open network",
    icon: Network,
    // openTab lands it in the focused group; the navigation reveals the workspace.
    run: (c) => {
      openTab({ kind: "network", networkId: n.id })
      c.navigate(projectLocation(useTabStore.getState()))
    },
  }))
}

export function runCommands(runs: { id: string; workflow: string }[]): Command[] {
  return runs.map((r) => ({
    id: `run.${r.id}`,
    label: r.workflow,
    group: "Open run",
    icon: Play,
    run: (c) => c.navigate(`/runs/${r.id}`),
  }))
}

/** Static + dynamic commands the given context allows, grouped in declaration order. */
export function groupedCommands(ctx: CommandCtx, dynamic: Command[] = []): [string, Command[]][] {
  const groups = new Map<string, Command[]>()
  for (const cmd of [...commands, ...dynamic]) {
    if (cmd.enabled && !cmd.enabled(ctx)) continue
    const bucket = groups.get(cmd.group)
    if (bucket) bucket.push(cmd)
    else groups.set(cmd.group, [cmd])
  }
  return [...groups]
}
