import { Link } from "react-router"
import { useResolvedRun } from "@/lib/api/queries"
import { RunStatusDot } from "@/components/run-status"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { projectPath } from "@/lib/open"

const CHIP_CLASS =
  "inline-flex w-fit items-center gap-1.5 rounded-md border bg-card px-2 py-0.5 text-xs hover:bg-accent"

/**
 * Inline run reference in chat. Status comes from the polled active-run list
 * for free while the run is live; a finished run falls back to a one-shot fetch
 * so old messages still read the current state. Renders as a plain span until
 * the run's project is known, since there is nowhere to link to before then.
 */
export function RunChip({ runId, name }: { runId: string; name: string }) {
  const { status, projectId } = useResolvedRun(runId)

  const content = (
    <>
      {status && <RunStatusDot status={status} />}
      <span className="font-medium">{name}</span>
      {status && <span className="text-muted-foreground">{RUN_STATUS_LABEL[status]}</span>}
    </>
  )

  if (!projectId) {
    return (
      <span title={runId} className={CHIP_CLASS}>
        {content}
      </span>
    )
  }

  return (
    <Link to={projectPath(projectId, { kind: "run", runId })} title={runId} className={CHIP_CLASS}>
      {content}
    </Link>
  )
}
