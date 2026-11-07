import { isTerminalRun, useResolvedRun } from "@/lib/api/queries"
import { RunStatusDot } from "@/components/run-status"
import { formatDuration } from "@/lib/format"
import { tabHref } from "@/workspace"
import { runStatusLabel } from "@/lib/run-status"
import { useTick } from "@/lib/use-tick"
import { MonitorChip } from "@/components/MonitorChip"

/**
 * Inline run reference in chat. Status comes from the polled active-run list
 * for free while the run is live; a finished run falls back to a one-shot fetch
 * so old messages still read the current state. Renders as a plain span until
 * the run's project is known, since there is nowhere to link to before then.
 * No detail line - the run tab itself carries the logs.
 */
export function RunChip({ runId, name }: { runId: string; name: string }) {
  const { status, projectId, startedAt, completedAt, exitCode, cancelling } = useResolvedRun(
    runId,
    undefined,
    { throwOnError: false },
  )
  const terminal = status !== undefined && isTerminalRun(status)
  // Ticks a live run's duration. A settled one never needs the wall clock again,
  // and neither does one with no start time yet - there's no duration to render.
  useTick(startedAt != null && !terminal)

  const showExitCode = (status === "FAILED" || status === "CRASHED") && exitCode != null
  const label = status
    ? runStatusLabel(status, cancelling) + (showExitCode ? ` · exit ${exitCode}` : "")
    : ""
  const duration = startedAt ? formatDuration(startedAt, terminal ? completedAt : undefined) : null

  return (
    <MonitorChip
      dot={status ? <RunStatusDot status={status} cancelling={cancelling} /> : null}
      name={name}
      label={label}
      duration={duration}
      title={runId}
      to={projectId ? tabHref({ kind: "run", runId, projectId }) : undefined}
    />
  )
}
