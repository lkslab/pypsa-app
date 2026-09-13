import {
  ArrowLeftToLine,
  ArrowRightLeft,
  ArrowRightToLine,
  Columns2,
  FileText,
  Folder,
  FolderOpen,
  GitCompareArrows,
  Map as MapIcon,
  Monitor,
  Moon,
  Network,
  PanelLeft,
  PanelRight,
  Play,
  Plus,
  Settings,
  Shield,
  Sun,
  Table,
  X,
  type LucideIcon,
} from "lucide-react"
import { createProjectReport } from "@/lib/api/queries"
import { KEYS } from "@/lib/keys"
import { requestCloseTab } from "@/stores/close-guard"
import { showDialog } from "@/stores/dialogs"
import {
  activeEntry,
  focusedGroup,
  focusedGroupIdOf,
  groupsOf,
  isEditorEmpty,
  openTab,
  setFocusedTabState,
  useTabStore,
} from "@/stores/tabs"
import { useThemeStore } from "@/stores/theme"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { standalonePath } from "@/lib/open"

export interface CommandCtx {
  /** Set when the focused workspace tab is a network. */
  networkId?: string
  runsEnabled?: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister?: boolean
  /** Whether the workspace route is on screen — gates the Editor and View commands. */
  inWorkspace?: boolean
  /** True in local mode, gates commands that need a real filesystem (e.g. Import project). */
  isLocal?: boolean
  /**
   * Whether the active workspace project (if any) is one the caller can write
   * to. A viewer's upload only 403s, so Import network falls back to the
   * caller's personal project instead of naming a project it can't write to.
   */
  canEditActiveProject?: boolean
  /** Route navigation, supplied by the palette (commands have no hook scope). */
  navigate: (to: string) => void
}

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

const inWorkspace = (ctx: CommandCtx) => !!ctx.inWorkspace

/** Static commands. Later features append here; the palette component never changes. */
export const commands: Command[] = [
  {
    id: "create.network",
    label: "Import network",
    group: "Create",
    icon: Plus,
    // Inside a workspace the new network files under that project; outside
    // one (the global Networks list), or when the active project is one the
    // caller can only view, it falls back to the caller's personal project.
    run: (c) => {
      const projectId = useTabStore.getState().activeProjectId
      showDialog({
        kind: "uploadNetwork",
        projectId: projectId && c.canEditActiveProject ? projectId : undefined,
      })
    },
  },
  {
    id: "create.open",
    label: "Import project",
    group: "Create",
    icon: FolderOpen,
    // The register endpoint only exists in local mode.
    enabled: (c) => !!c.isLocal,
    run: () => showDialog({ kind: "open-local" }),
  },

  {
    id: "create.report",
    label: "Create report",
    group: "Create",
    icon: FileText,
    // A report lives inside a project, so outside a workspace there is nothing
    // to create it into.
    enabled: (c) => inWorkspace(c),
    run: (c) => {
      const projectId = useTabStore.getState().activeProjectId
      if (!projectId) return
      const networkIds = c.networkId ? [c.networkId] : []
      void createProjectReport(projectId, networkIds).then((report) => {
        if (report) openTab({ kind: "report", reportId: report.id })
      })
    },
  },

  { id: "nav.networks", label: "Networks", group: "Navigation", icon: Network, run: (c) => c.navigate("/networks") },
  {
    id: "nav.runs",
    label: "Runs",
    group: "Navigation",
    icon: Play,
    enabled: (c) => !!c.runsEnabled,
    run: (c) => c.navigate("/runs"),
  },
  {
    id: "nav.projects",
    label: "Projects",
    group: "Navigation",
    icon: Folder,
    run: (c) => c.navigate("/projects"),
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

  {
    id: "view.changes",
    label: "Open changes",
    group: "View",
    icon: GitCompareArrows,
    // The changes view belongs to a project, so there is nothing to open outside one.
    enabled: inWorkspace,
    run: () => {
      if (useTabStore.getState().activeProjectId) openTab({ kind: "changes" })
    },
  },
  {
    id: "view.map",
    label: "View: Map",
    group: "View",
    icon: MapIcon,
    // Nothing to draw a map of outside a focused network tab.
    enabled: (c) => !!c.networkId,
    run: () => setFocusedTabState({ view: "map" }),
  },
  {
    id: "view.tables",
    label: "View: Tables",
    group: "View",
    icon: Table,
    enabled: (c) => !!c.networkId,
    run: () => setFocusedTabState({ view: "tables" }),
  },
  {
    id: "editor.close",
    label: "Close editor",
    group: "Editor",
    icon: X,
    enabled: (c) => inWorkspace(c) && !!focusedTab().entry,
    run: () => {
      const { group, entry } = focusedTab()
      if (entry) requestCloseTab(group.id, entry.key)
    },
  },
  {
    id: "editor.moveLeft",
    label: "Move editor left",
    group: "Editor",
    icon: ArrowLeftToLine,
    enabled: (c) => {
      if (!inWorkspace(c)) return false
      const { group, entry } = focusedTab()
      return !!entry && group.entries.findIndex((e) => e.key === entry.key) > 0
    },
    run: () => moveFocusedTab(-1),
  },
  {
    id: "editor.moveRight",
    label: "Move editor right",
    group: "Editor",
    icon: ArrowRightToLine,
    enabled: (c) => {
      if (!inWorkspace(c)) return false
      const { group, entry } = focusedTab()
      return !!entry && group.entries.findIndex((e) => e.key === entry.key) < group.entries.length - 1
    },
    run: () => moveFocusedTab(1),
  },
  {
    id: "editor.splitRight",
    label: "Split editor right",
    group: "Editor",
    icon: Columns2,
    enabled: (c) => inWorkspace(c) && !!focusedTab().entry,
    run: () => {
      const { s, group, entry } = focusedTab()
      if (entry) s.splitRight(group.id, entry.key)
    },
  },
  {
    id: "editor.moveToOtherGroup",
    label: "Move editor to other group",
    group: "Editor",
    icon: ArrowRightLeft,
    enabled: (c) => {
      if (!inWorkspace(c)) return false
      const { s, group, entry } = focusedTab()
      return !!entry && (groupsOf(s).length > 1 || group.entries.length > 1)
    },
    run: () => {
      const { s, group, entry } = focusedTab()
      if (entry) s.moveToOtherGroup(group.id, entry.key)
    },
  },
  {
    id: "editor.focusOtherGroup",
    label: "Focus other editor group",
    group: "Editor",
    icon: Columns2,
    enabled: (c) => inWorkspace(c) && groupsOf(useTabStore.getState()).length > 1,
    run: () => {
      const s = useTabStore.getState()
      const other = groupsOf(s).find((g) => g.id !== focusedGroupIdOf(s))
      if (other) s.focusGroup(other.id)
    },
  },
  {
    id: "panel.sidebar",
    label: "Toggle sidebar",
    group: "View",
    icon: PanelLeft,
    shortcut: KEYS.sidebar,
    enabled: inWorkspace,
    run: () => useWorkspaceLayout.getState().toggle("sidebar"),
  },
  {
    id: "panel.chat",
    label: "Toggle chat",
    group: "View",
    icon: PanelRight,
    shortcut: KEYS.chat,
    enabled: (c) => inWorkspace(c) && !isEditorEmpty(useTabStore.getState()),
    run: () => useWorkspaceLayout.getState().toggle("chat"),
  },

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
    label: "Theme: light",
    group: "Theme",
    icon: Sun,
    run: () => useThemeStore.getState().setTheme("light"),
  },
  {
    id: "theme.dark",
    label: "Theme: dark",
    group: "Theme",
    icon: Moon,
    run: () => useThemeStore.getState().setTheme("dark"),
  },
  {
    id: "theme.system",
    label: "Theme: system",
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
    // A network from the global list opens on its own page, outside any project.
    run: (c) => c.navigate(standalonePath({ kind: "network", networkId: n.id })),
  }))
}

export function projectCommands(projects: { id: string; name: string }[]): Command[] {
  return projects.map((p) => ({
    id: `project.${p.id}`,
    label: p.name,
    group: "Open project",
    icon: Folder,
    run: (c) => c.navigate(`/projects/${p.id}`),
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
