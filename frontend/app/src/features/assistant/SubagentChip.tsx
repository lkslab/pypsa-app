import type { SubagentRefPart } from "@/lib/api/client"
import { MonitorChip } from "@/components/MonitorChip"
import { OutcomeDot } from "@/components/run-status"
import { formatDuration } from "@/lib/format"
import { OUTCOME_LABEL } from "@/lib/monitor-status"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"

/**
 * A dispatched subagent call, inline in the parent's event stream. Shows a
 * mark, name and settled outcome, and opens the child transcript on click,
 * disabled once there is nowhere to open it.
 */
export function SubagentChip({ part }: { part: SubagentRefPart }) {
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const openSubagent = useWorkspaceLayout((s) => s.openSubagent)
  const sessionId = part.session_id

  return (
    <MonitorChip
      dot={<OutcomeDot status={part.status} />}
      name={part.name}
      label={OUTCOME_LABEL[part.status]}
      duration={part.finished_at ? formatDuration(part.started_at, part.finished_at) : null}
      detail={part.error}
      disabled={!activeProjectId || !sessionId}
      onClick={() => {
        if (activeProjectId && sessionId) openSubagent(activeProjectId, sessionId)
      }}
    />
  )
}
