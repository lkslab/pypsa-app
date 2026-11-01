import {
  ArrowLeftToLine,
  ArrowRightLeft,
  ArrowRightToLine,
  Columns2,
  FileText,
  Folder,
  FolderOpen,
  Map as MapIcon,
  MessageSquare,
  Monitor,
  Moon,
  PanelLeft,
  PanelRight,
  Plus,
  Settings,
  Shield,
  Sun,
  Table,
  X,
} from "lucide-react"
import type { ComponentType } from "react"
import { createProjectReport } from "@/lib/api/queries"
import { KEYS } from "@/lib/keys"
import { closeTab } from "@/workspace"
import { openSettings, showDialog } from "@/stores/dialogs"
import {
  activeEntry,
  focusedGroup,
  focusedGroupIdOf,
  groupsOf,
  isEditorEmpty,
  KINDS,
  openTab,
  setFocusedFields,
  showChat,
  toggleChat,
  useTabStore,
} from "@/workspace"
import { useThemeStore } from "@/stores/theme"
import { runLabel } from "@/lib/run-label"

export interface CommandCtx {
  /** Set to the record path when the focused workspace tab is a network. */
  networkPath?: string
  /** Runs are enabled on this deployment. */
  runsEnabled?: boolean
  /** The administration surface is meaningful — there are other accounts to manage. */
  canAdminister?: boolean
  /** Whether the workspace route is on screen — gates the Editor and View commands. */
  inWorkspace?: boolean
  /** True in local mode, gates commands that need a real filesystem (e.g. Import project). */
  isLocal?: boolean
  /** False, or no active project, opens Upload network with no project so the dialog creates one instead of naming one the caller can't write to. */
  canEditActiveProject?: boolean
  /** Route navigation, supplied by the palette (commands have no hook scope). */
  navigate: (to: string) => void
  /** Expand or collapse the sidebar, supplied by the shell through the palette's host. */
  toggleSidebar: () => void
  /** Make a chat session the project's active one, supplied by the shell through the palette's host. */
  selectSession: (projectId: string, sessionId: string) => void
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
  icon?: ComponentType<{ className?: string }>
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
    label: "Upload network",
    group: "Create",
    icon: Plus,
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
    run: () => {
      const projectId = useTabStore.getState().activeProjectId
      if (!projectId) return
      void createProjectReport(projectId).then((report) => {
        if (report) openTab({ kind: "report", reportId: report.id, projectId })
      })
    },
  },

  {
    id: "nav.projects",
    label: "Projects",
    group: "Navigation",
    icon: Folder,
    run: (c) => c.navigate("/projects"),
  },
  { id: "nav.settings", label: "Settings", group: "Navigation", icon: Settings, run: () => openSettings() },
  {
    id: "nav.admin",
    label: "Administration",
    group: "Navigation",
    icon: Shield,
    enabled: (c) => !!c.canAdminister,
    run: (c) => c.navigate("/admin/users"),
  },

  {
    id: "view.map",
    label: "View: Map",
    group: "View",
    icon: MapIcon,
    // Nothing to draw a map of outside a focused network tab.
    enabled: (c) => !!c.networkPath,
    run: () => setFocusedFields({ section: "map" }),
  },
  {
    id: "view.tables",
    label: "View: Tables",
    group: "View",
    icon: Table,
    enabled: (c) => !!c.networkPath,
    run: () => setFocusedFields({ section: "tables" }),
  },
  {
    id: "editor.close",
    label: "Close editor",
    group: "Editor",
    icon: X,
    enabled: (c) => inWorkspace(c) && !!focusedTab().entry,
    run: () => {
      const { group, entry } = focusedTab()
      if (entry) closeTab(group.id, entry.key)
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
    run: (c) => c.toggleSidebar(),
  },
  {
    id: "panel.chat",
    label: "Toggle chat",
    group: "View",
    icon: PanelRight,
    shortcut: KEYS.chat,
    enabled: (c) => inWorkspace(c) && !isEditorEmpty(useTabStore.getState()),
    run: () => toggleChat(),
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

/** Only ready networks open; a converting or failed one has no record to show. */
export function networkCommands(
  networks: { path: string; name: string; state: string }[],
  projectId: string,
): Command[] {
  return networks
    .filter((n) => n.state === "ready")
    .map((n) => ({
      id: `network.${n.path}`,
      label: n.name,
      group: "Open network",
      icon: KINDS.network.Icon,
      run: () => openTab({ kind: "network", path: n.path, projectId }),
    }))
}

export function reportCommands(reports: { id: string; name: string }[], projectId: string): Command[] {
  return reports.map((r) => ({
    id: `report.${r.id}`,
    label: r.name,
    group: "Open report",
    icon: KINDS.report.Icon,
    run: () => openTab({ kind: "report", reportId: r.id, projectId }),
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

export function runCommands(
  runs: { id: string; workflow: string; configfile?: string | null }[],
  projectId: string,
): Command[] {
  return runs.map((r) => ({
    id: `run.${r.id}`,
    label: runLabel(r.configfile, r.workflow),
    group: "Open run",
    icon: KINDS.run.Icon,
    run: () => openTab({ kind: "run", runId: r.id, projectId }),
  }))
}

export function sessionCommands(sessions: { id: string; name: string }[], projectId: string): Command[] {
  return sessions.map((s) => ({
    id: `chat.${s.id}`,
    label: s.name,
    group: "Open chat",
    icon: MessageSquare,
    run: (c) => {
      c.selectSession(projectId, s.id)
      showChat()
    },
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
