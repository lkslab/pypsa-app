import { useRun } from "@/lib/api/queries"
import { runStatusLabel } from "@/lib/run-status"
import { RunStatusDot } from "@/components/run-status"

/** Appends the backend's status reason, when there is one, to the dot's own label. */
export function RunStatusGlyph({ desc }: { desc: { runId: string } }) {
  const { data: run } = useRun(desc.runId, { throwOnError: false })
  if (!run) return null
  const label = runStatusLabel(run.status, run.cancelling)
  const title = run.status_reason ? `${label}: ${run.status_reason}` : label
  return (
    <RunStatusDot
      status={run.status}
      cancelling={run.cancelling}
      title={title}
      className="size-3"
    />
  )
}
