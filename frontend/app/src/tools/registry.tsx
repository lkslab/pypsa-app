import { lazy } from "react"
import { FileText, Info, ListChecks, ListTree, Play, Sparkles } from "lucide-react"
import { PypsaIcon } from "@/components/PypsaIcon"
import { useAuth } from "@/stores/auth"
import { useActiveRunCount } from "@/lib/api/queries"
import { useActiveTaskCount } from "@/stores/tasks"
import { useDockStore } from "@/stores/docks"
import { TOOL_DEFAULT_DOCK, type DockId, type ToolCtx, type ToolDefinition, type ToolId } from "./types"

// Actions load from their tool's chunk, which is already loading whenever they show.
const OutlineTool = lazy(() => import("@/features/workspace/OutlinePanel"))
const NetworksTool = lazy(() => import("@/features/networks/NetworksTool"))
const NetworksToolActions = lazy(() =>
  import("@/features/networks/NetworksTool").then((m) => ({ default: m.NetworksToolActions })),
)
const ReportsTool = lazy(() => import("@/features/reports/ReportsTool"))
const ReportsToolActions = lazy(() =>
  import("@/features/reports/ReportsTool").then((m) => ({ default: m.ReportsToolActions })),
)
const RunsTool = lazy(() => import("@/features/runs/RunsTool"))
const RunsToolActions = lazy(() =>
  import("@/features/runs/RunsTool").then((m) => ({ default: m.RunsToolActions })),
)
const TasksTool = lazy(() => import("@/features/tasks/TasksTool"))
const ClearFinishedTasks = lazy(() =>
  import("@/features/tasks/TasksTool").then((m) => ({ default: m.ClearFinishedTasks })),
)
const InspectorTool = lazy(() => import("@/features/workspace/InspectorTool"))
const AssistantTool = lazy(() => import("@/features/assistant/AssistantTool"))

// Half a panel of mocked answers reads as broken, so the assistant stays hidden
// until it is real.
export const ASSISTANT_ENABLED = import.meta.env.VITE_ASSISTANT === "1"

function useRunsBadge() {
  const { runsEnabled } = useAuth()
  const runs = useActiveRunCount({ enabled: runsEnabled })
  return { count: runs.active, alert: runs.failed }
}

function useTasksBadge() {
  return { count: useActiveTaskCount() }
}

/**
 * Every dockable tool, declared once. The shell reads this and the dock store; it
 * never learns what a tool is or where it belongs.
 */
export const TOOLS: ToolDefinition[] = [
  {
    id: "outline",
    title: "Outline",
    icon: ListTree,
    component: OutlineTool,
  },
  {
    id: "networks",
    title: "Networks",
    icon: PypsaIcon,
    component: NetworksTool,
    actions: NetworksToolActions,
  },
  {
    id: "reports",
    title: "Reports",
    icon: FileText,
    component: ReportsTool,
    actions: ReportsToolActions,
  },
  {
    id: "runs",
    title: "Runs",
    icon: Play,
    component: RunsTool,
    actions: RunsToolActions,
    enabled: (ctx) => ctx.runsEnabled,
    useBadge: useRunsBadge,
  },
  {
    id: "tasks",
    title: "Tasks",
    icon: ListChecks,
    component: TasksTool,
    actions: ClearFinishedTasks,
    useBadge: useTasksBadge,
  },
  {
    id: "inspector",
    title: "Inspector",
    icon: Info,
    component: InspectorTool,
  },
  {
    id: "assistant",
    title: "AI",
    icon: Sparkles,
    component: AssistantTool,
    enabled: (ctx) => ctx.assistantEnabled,
  },
]

export const toolById = Object.fromEntries(TOOLS.map((t) => [t.id, t])) as Record<ToolId, ToolDefinition>

/** Default docks live in types.ts so the store can normalise without loading tools. */
export { TOOL_DEFAULT_DOCK }

export function useToolCtx(): ToolCtx {
  const { runsEnabled } = useAuth()
  return { runsEnabled: !!runsEnabled, assistantEnabled: ASSISTANT_ENABLED }
}

export function isToolEnabled(tool: ToolDefinition, ctx: ToolCtx) {
  return tool.enabled ? tool.enabled(ctx) : true
}

/**
 * Toggle by effective visibility. A dock with nothing showable is a no-op, so
 * `open` cannot drift out of step with what is on screen and one press always
 * works once the dock has something to show.
 */
export function toggleDock(dock: DockId, ctx: ToolCtx) {
  const { docks, setDockOpen } = useDockStore.getState()
  const state = docks[dock]
  if (!state.tools.some((id) => isToolEnabled(toolById[id], ctx))) return
  setDockOpen(dock, !state.open)
}
