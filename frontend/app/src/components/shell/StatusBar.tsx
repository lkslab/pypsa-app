import { Loader2 } from "lucide-react"
import { useAuth } from "@/stores/auth"
import { useActiveRunCount, useNetwork } from "@/lib/api/queries"
import { useActiveTaskCount } from "@/stores/tasks"
import { revealTool } from "@/stores/docks"
import { useFocusedNetworkId } from "@/stores/tabs"
import type { ToolId } from "@/tools/types"

/** One badge per kind of activity, each opening the tool that shows it. */
function ActivityBadge({ count, label, tool }: { count: number; label: string; tool: ToolId }) {
  if (count === 0) return null
  return (
    <button className="flex items-center gap-1 hover:text-foreground" onClick={() => revealTool(tool)}>
      <Loader2 className="size-3 animate-spin" />
      {count} {label}
      {count === 1 ? "" : "s"}
    </button>
  )
}

export function StatusBar() {
  const { version, runsEnabled } = useAuth()
  const activeTasks = useActiveTaskCount()
  const activeRuns = useActiveRunCount({ enabled: runsEnabled }).active

  const { data: network } = useNetwork(useFocusedNetworkId())

  const dims = network?.dimensions
  const dimText = dims
    ? `${dims.timesteps.count} snapshots · ${dims.periods.count} periods · ${dims.scenarios.count} scenarios`
    : null

  return (
    <footer className="flex h-[22px] shrink-0 items-center gap-4 border-t border-chrome-border bg-chrome px-3 text-[12px] text-muted-foreground print:hidden">
      {network && <span className="truncate">{network.filename}</span>}
      {dimText && <span className="hidden sm:inline">{dimText}</span>}
      <span className="ml-auto" />
      <ActivityBadge count={activeRuns} label="run" tool="runs" />
      <ActivityBadge count={activeTasks} label="task" tool="tasks" />
      {version && (
        <span>
          pypsa {version.pypsa_version} · app {version.version}
        </span>
      )}
    </footer>
  )
}
