import { Workflow } from "lucide-react"
import type { SubagentRefPart } from "@/lib/api/client"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { parseEnvelope } from "./subagent"

const CHIP_CLASS =
  "inline-flex w-fit items-center gap-1.5 rounded-md border bg-card px-2 py-0.5 text-xs hover:bg-accent disabled:pointer-events-none disabled:opacity-60"

/**
 * A dispatched subagent call, inline in the parent's event stream: mark, name,
 * and whether the child finished or failed. Opens the child transcript on
 * click. No status beyond finished/failed - the child's own turn has the rest.
 */
export function SubagentChip({ part }: { part: SubagentRefPart }) {
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const openSubagent = useWorkspaceLayout((s) => s.openSubagent)
  const envelope = parseEnvelope(part.envelope ?? {})
  const sessionId = part.session_id

  return (
    <button
      type="button"
      disabled={!activeProjectId || !sessionId}
      onClick={() => {
        if (activeProjectId && sessionId) openSubagent(activeProjectId, sessionId)
      }}
      className={CHIP_CLASS}
    >
      <Workflow className="size-3 shrink-0" />
      <span className="font-medium">{part.name}</span>
      <span className="text-muted-foreground">{envelope.error === null ? "Finished" : "Failed"}</span>
    </button>
  )
}
