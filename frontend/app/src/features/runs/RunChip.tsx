import { Link } from "react-router"
import { useActiveRunSummaries, useRun } from "@/lib/api/queries"
import type { RunStatus } from "@/lib/api/client"
import { RunStatusDot } from "@/components/run-status"
import { RUN_STATUS_LABEL } from "@/lib/run-status"

/**
 * Inline run reference in chat. Status comes from the polled active-run list
 * for free while the run is live; a finished run falls back to a one-shot fetch
 * so old messages still read the current state.
 */
export function RunChip({ runId, name }: { runId: string; name: string }) {
  const fromActive = useActiveRunSummaries()?.find((r) => r.id === runId)
  // Only fetch when the active list does not already carry it, so terminal runs
  // resolve once without joining the polling loop.
  const fallback = useRun(fromActive ? undefined : runId)
  const status = (fromActive?.status ?? fallback.data?.status) as RunStatus | undefined

  return (
    <Link
      to={`/runs/${runId}`}
      title={runId}
      className="inline-flex w-fit items-center gap-1.5 rounded-md border bg-card px-2 py-0.5 text-xs hover:bg-accent"
    >
      {status && <RunStatusDot status={status} />}
      <span className="font-medium">{name}</span>
      {status && <span className="text-muted-foreground">{RUN_STATUS_LABEL[status]}</span>}
    </Link>
  )
}
